"""music_edit: cut a song to a length, the way an editor does it, as a sequence in a new bin.

  stage="plan"   find the edits (musicfit), render the result as a WAV to listen to, write both to
                 ~/.binrunner/reports/<project>/music_<stamp>/. Writes nothing to any project.
  stage="build"  apply=true, Avid closed: write the edit as a sequence in a NEW bin `_BINRUNNER/BR MUSIC <YYMMDD>[.n]` of a
                 duplicate project: the song's own clip, cut on the beat, with an Avid audio dissolve on every join.

The length is a time ("0:30", "1:05", 30) or the length of a sequence in the project. The song keeps its own top and its
own ending. Three kinds of result, best first: "clean" (the join sits at the same place in a repeat), "by_ear" (on the
beat, in a similar passage: listen to it), "dissolve" (the top and the ending joined by a one-second dissolve on the beat).
ending="fade" plays the song from its top and fades it out instead.
"""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, tempfile, time

import avb
from avb.file import AVBFile
from avb.mobid import MobID

from . import avbfx, avb_container, avb_integrity, binread, config, cutwalk, guard, mediaindex, musicfit, newbin, papercut
from . import paths, project as proj, seqcheck, store
from .mobid import norm_id

TOOL = "music_edit"
NOT_SOURCE = re.compile(r"(^|/)(_BINRUNNER|_DUPLICATES|AAF EXPORTS)", re.I)
FADE_S = 2.0


def seconds(v):
    """30, "30", "0:30", "1:05.5" -> seconds."""
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", str(v).strip())
    if not m or (m[1] and float(m[2]) >= 60):
        raise ValueError(f"length {v!r} is not a time: give seconds (30) or minutes and seconds (1:05)")
    return int(m[1] or 0) * 60 + float(m[2])


def _bins(project, name=None):
    if name:
        return [proj.resolve_bin(project, name)]
    return [b["path"] for b in proj.list_bins(project) if not b["trash"] and not NOT_SOURCE.search(b["bin"])]


def find_song(project, clip, bin=None):
    """(bin path, item) of the one master clip called `clip`: the exact name first, then a part of it. Clips without
    picture win over clips with picture."""
    want = clip.lower()
    hits = {}
    for p in _bins(project, bin):
        for it in binread.read_bin(p, with_media=True).to_dict()["items"]:
            if it["kind"] == "clip" and it["audio_tracks"] and want in it["name"].lower():
                hits.setdefault(it["mob_id"], (p, it))
    rows = list(hits.values())
    for better in (lambda i: i["name"].lower() == want, lambda i: not i["video_tracks"]):
        rows = [r for r in rows if better(r[1])] or rows
    if not rows:
        raise LookupError(f"no clip with sound called {clip!r} in this project" + (f" (bin {bin})" if bin else ""))
    if len(rows) > 1:
        raise LookupError(f"{clip!r} fits several clips, name one: {sorted({r[1]['name'] for r in rows})[:12]}")
    return rows[0]


def song_file(item):
    """The sound file behind a clip: the linked file, else Avid's own media for its first sound track."""
    for m in item["media"]:
        if m["kind"] == "linked" and m.get("path"):
            if paths.on_network(m["path"]):
                raise RuntimeError(f"{item['name']} plays from a network drive ({m['path']}): copy it to a local drive first")
            if paths.exists(m["path"]):
                return m["path"]
    lk = mediaindex.lookup()
    found = [lk.get(mediaindex.umid_key(m["media_mob_id"])) for m in item["media"] if m["kind"] == "managed" and m.get("media_mob_id")]
    found = sorted(p for p in found if p and os.path.exists(p) and os.path.basename(p).upper().startswith("A"))
    if not found:
        raise FileNotFoundError(f"the media of {item['name']} is offline on this Mac")
    return found[0]


def _sequence_seconds(project, name):
    hits = [(p, i) for p in _bins(project) for i in binread.read_bin(p, with_media=False).to_dict()["items"]
            if i["kind"] == "sequence" and i["name"].lower() == name.lower()]
    lengths = {(i["length"], i["edit_rate"]) for _, i in hits}
    if len(lengths) != 1:
        raise LookupError(f"no sequence called {name!r}" if not hits else f"several sequences called {name!r} with different lengths")
    n, rate = lengths.pop()
    return n / float(rate)


def _stamp(item):
    return [item["mob_id"], item["name"], item["length"], sorted(m.get("path") or m.get("media_mob_id") or "" for m in item["media"])]


def plan(project, clip, length=None, sequence=None, tolerance=1.0, ending="song", bin=None, dissolve=2, choice=1):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    if ending not in ("song", "fade"):
        return {"ok": False, "stage": "plan", "refused": "ending is 'song' (its own ending) or 'fade'"}
    if (length is None) == (sequence is None):
        return {"ok": False, "stage": "plan", "refused": "give the length (such as 0:30) or a sequence to fit, one of the two"}
    if not 1 <= int(dissolve) <= 48 or not 0.1 <= float(tolerance) <= 30:
        return {"ok": False, "stage": "plan", "refused": "dissolve is 1 to 48 frames, tolerance 0.1 to 30 seconds"}
    target = seconds(length) if length is not None else _sequence_seconds(root, sequence)
    if target < 8:
        return {"ok": False, "stage": "plan", "refused": "8 seconds is the shortest edit"}
    src, item = find_song(root, clip, bin)
    media = paths.check_read(song_file(item))
    fps = float(item["edit_rate"])
    if abs(fps - 23.976) < papercut.RATE_TOL:
        fps = 24000 / 1001
    elif abs(fps - 29.97) < papercut.RATE_TOL:
        fps = 30000 / 1001
    elif abs(fps - 59.94) < papercut.RATE_TOL:
        fps = 60000 / 1001
    if fps > 120:
        return {"ok": False, "stage": "plan", "refused": f"{item['name']} runs at {fps:g} units a second, not at a frame rate: link it in the project first"}
    song = musicfit.analyse(media, fps)
    options = []
    if ending == "fade":
        p = musicfit.fade_out(song, target)
        options = [dict(p, quality="fade")] if p else []
    else:
        options = [dict(p, quality="clean") for p in musicfit.fit(song, target, tolerance)]
        if len(options) < 3:
            options += [dict(p, quality="by_ear") for p in musicfit.fit(song, target, tolerance, musicfit.BY_EAR) if p["alike"] < musicfit.CLEAN][:3 - len(options)]
        p = musicfit.blend(song, target, tolerance) if len(options) < 3 else None
        options += [dict(p, quality="dissolve")] if p else []
    base = {"stage": "plan", "clip": item["name"], "bin": os.path.relpath(src, root), "song_length": round(song["end"], 1),
            "target": round(target, 2), "fps": round(fps, 3)}
    if not options:
        short = song["end"] < target
        return {**base, "ok": False, "refused": "the song is shorter than that and has no phrase that repeats cleanly to make it longer" if short
                else "no edit of this song comes out at that length", "lengths_that_work": musicfit.near(song, target)}
    if not 1 <= int(choice) <= len(options):
        return {**base, "ok": False, "refused": f"choice is 1 to {len(options)}"}
    out = os.path.join(newbin.REPORT_DIR, pname, "music_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    for n, o in enumerate(options, 1):
        o["frames"] = musicfit.frames(o, fps, int(dissolve), item["length"])
        fade = int(round(FADE_S * fps)) if o.get("fade") else 0
        o["fade_frames"] = fade
        o["preview"] = os.path.join(out, f"option_{n}.wav")
        musicfit.render(media, o["frames"], fps, o["preview"], fade)
    run = {**base, "when": dt.datetime.now().isoformat(timespec="seconds"), "project": pname, "source_bin": os.path.relpath(src, root), "mob_id": item["mob_id"],
           "source": _stamp(item), "audio_tracks": min(2, item["audio_tracks"]), "choice": int(choice), "options": options}
    json.dump(run, open(os.path.join(out, "run.json"), "w"), indent=1)
    best = options[int(choice) - 1]
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {item['name']} to {target:.1f} s, {best['quality']}", {"run": out})
    say = [{"option": n, "quality": o["quality"], "length": o["length"], "alike": o["alike"],
            "edits": [f"{e['kind']} from {_mmss(e['out'])} to {_mmss(e['in'])}" for e in o["edits"]] or ["none"], "preview": o["preview"]}
           for n, o in enumerate(options, 1)]
    return {**base, "ok": True, "run": out, "options": say, "chosen": int(choice),
            "listen": None if best["quality"] in ("clean", "fade") else "listen to the preview before building: this edit is on the beat but not at an exact repeat",
            "next": "stage='build' with apply=true (Avid closed) builds the chosen option; choice=N takes another one"}


def _mmss(s):
    return f"{int(s // 60)}:{s % 60:05.2f}"


def changed(src, r):
    """True when the song clip of a plan is gone from its bin or is not the same any more."""
    now = next((i for i in binread.read_bin(src, with_media=True).to_dict()["items"] if i["mob_id"] == r["mob_id"]), None)
    return now is None or _stamp(now) != r["source"]


def music_parts(g, keep, song_id, tid, pieces, rate, fade=0):
    """The song on one track: its pieces with an audio dissolve ending on every cut, and the fade at the end."""
    out = []
    for p in pieces:
        d = p["dissolve"]
        if d:
            out.append(avbfx.dissolve(g, keep, d, d, rate))
        out.append(papercut._clip(g, None, "sound", song_id, tid, p["in"] - d, p["len"] + d, rate))
    if fade:
        out += [avbfx.dissolve(g, keep, fade, fade, rate), papercut._filler(g, "sound", fade, rate)]
    return out


def _format_source(root, rate):
    """A bin with an Avid-made sequence at this rate to take the sequence format from: the configured template, else any
    sequence of the project with V1, A1 and A2."""
    def has(path, name=None):
        with avb.open(path) as f:
            for i in f.content.items:
                m = i.mob
                if m.mob_type == "CompositionMob" and (i.user_placed or name) and (name is None or m.name == name) \
                        and binread._kind(m) == "sequence" and papercut.same_rate(m.edit_rate, rate) \
                        and {(t.media_kind, t.index) for t in m.tracks} >= set(papercut.WANT):
                    return m.name
        return None
    tbin = os.path.expanduser(config.setting("stringout_template_bin", "") or "")
    if tbin and os.path.isfile(tbin):
        name = has(tbin, config.setting("stringout_template", "STRINGOUT_TEMPLATE"))
        if name:
            return tbin, name
    for p in sorted(_bins(root), key=os.path.getsize):
        work = tempfile.mkdtemp(prefix="binrunner-")
        try:
            c = shutil.copy2(p, os.path.join(work, "t.avb"))
            name = has(c)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if name:
            return p, name
    raise LookupError("this project has no sequence at the song's frame rate to take the format from: make an empty one in Avid "
                      "(V1, A1, A2), or set stringout_template_bin and stringout_template")


def write_bin(source_bin, mob_id, pieces, tracks, out_path, name, template_bin, template, fade=0):
    """The offline build. `source_bin` and `template_bin` are private copies. Returns the new sequence's mob id."""
    keep, walk = papercut._keep, papercut._walk
    if os.path.exists(out_path):
        raise FileExistsError(out_path)
    now = dt.datetime.now().replace(microsecond=0)
    papercut._KEEP.clear()
    with avb.open(source_bin) as f, avb.open(template_bin) as tf:
        mobs = {str(i.mob.mob_id): i.mob for i in f.content.items}
        song = mobs[mob_id]
        tm = next(i.mob for i in tf.content.items if i.mob.name == template and i.mob.mob_type == "CompositionMob")
        g = AVBFile()
        gb = keep(g.content)
        chain = {}

        def reach(m):
            if str(m.mob_id) not in chain:
                chain[str(m.mob_id)] = m
                for o in walk(m):
                    if type(o).__name__ == "SourceClip" and str(o.mob_id) in mobs:
                        reach(mobs[str(o.mob_id)])
        reach(song)
        items = []
        for m in chain.values():
            it = g.create.BinItem()
            it.mob = keep(m.copy(g)); it.x = it.y = -30000; it.keyframe = 0; it.user_placed = False
            items.append(keep(it))
        seq = tm.copy(g)
        seq.mob_id = MobID.new(); seq.name = name; seq.creation_time = now; seq.last_modified = now
        keep(seq)
        rate = seq.edit_rate
        total = sum(p["len"] for p in pieces)

        def laid(tid):
            ends = [papercut._filler(g, "sound", 0, rate) for _ in range(2)]
            return ends[:1] + music_parts(g, keep, song.mob_id, tid, pieces, rate, fade) + ends[1:]
        seq.tracks = [t for t in seq.tracks if (t.media_kind, t.index) in papercut.WANT]
        seq.length = total
        sa = seq.property_data.get("session_attrs")
        if sa is not None:
            sa["_VIS_START"] = 0; sa["_VIS_END"] = total; keep(sa)
        for t in seq.tracks:
            keep(t)
            old = t.component
            if t.media_kind == "timecode" and type(old).__name__ != "Sequence":
                old.length = total; keep(old)
                continue
            c = g.create.Sequence(edit_rate=rate, media_kind=old.media_kind)
            c.components = laid(t.index) if t.media_kind == "sound" and t.index <= tracks else [papercut._filler(g, old.media_kind, total, rate)]
            t.component = keep(c)
        for o in walk(seq):
            a = o.property_data.get("attributes") if hasattr(o, "property_data") else None
            if a is not None and "_TMP_CRM" in a:                    # the template's own markers
                a.pop("_TMP_CRM"); keep(a); keep(o)
        it = g.create.BinItem()
        it.mob = seq; it.x = it.y = 100; it.keyframe = 0; it.user_placed = True
        items.append(keep(it))
        gb.items = items
        sid = str(seq.mob_id)
        g.write(out_path)
        papercut._KEEP.clear()
    avb_container.copy_type_only(out_path)
    return sid


def verify(path, sid, mob_id, pieces, tracks, fade=0):
    """Read the bin back and compare it with the plan, cut by cut and dissolve by dissolve."""
    out = {"container": bool(avb_container.check(path).get("ok")), "shared_objects": len(avb_integrity.shared(avb_integrity.owner_map(path)))}
    total = sum(p["len"] for p in pieces)
    bad = []
    with avb.open(path) as f:
        m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(sid))
        if {int(t.component.length) for t in m.tracks} | {int(m.length)} != {total}:
            bad.append("track lengths differ")
        for t in m.tracks:
            if t.media_kind != "sound" or t.index > tracks:
                continue
            got = [(type(o).__name__, int(o.length), int(getattr(o, "start_time", 0) if type(o).__name__ == "SourceClip" else 0),
                    norm_id(str(o.mob_id)) if type(o).__name__ == "SourceClip" else "") for o in t.component.components if int(o.length)]
            want = []
            for p in pieces:
                d = p["dissolve"]
                want += [("TransitionEffect", d, 0, "")] if d else []
                want.append(("SourceClip", p["len"] + d, p["in"] - d, norm_id(mob_id)))
            want += [("TransitionEffect", fade, 0, ""), ("Filler", fade, 0, "")] if fade else []
            if got != want:
                bad.append(f"A{t.index} reads back as {got}, the plan is {want}")
    rules = seqcheck.check_file(path)
    out["readback_mismatches"] = bad
    out["avid_rules"] = rules["by_rule"] or "pass"
    out["ok"] = out["container"] and not out["shared_objects"] and not bad and rules["ok"]
    return out


def build(project, run=None, apply=False, choice=None, name=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "music", run)
    r = json.load(open(os.path.join(run, "run.json")))
    n = int(choice or r["choice"])
    if not 1 <= n <= len(r["options"]):
        return {"ok": False, "stage": "build", "refused": f"choice is 1 to {len(r['options'])}"}
    o = r["options"][n - 1]
    tag, bin_name, dest = newbin.next_name(root, "BR MUSIC", dt.datetime.now().strftime("%y%m%d"))
    label = name or re.sub(r"[^A-Za-z0-9]+", "-", os.path.splitext(r["clip"])[0]).strip("-").upper()[:40]
    seq = f"{label}_{int(round(o['length']))}s_{tag}_BR"
    total = sum(p["len"] for p in o["frames"])
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "sequence": seq, "clip": r["clip"], "option": n,
            "quality": o["quality"], "edits": len(o["edits"]), "frames": total, "length": o["length"], "preview": o["preview"]}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the music edit")
    src = os.path.join(root, r["source_bin"])
    if changed(src, r):
        return {"ok": False, "stage": "build", "refused": "the music clip changed since this plan was made: run stage='plan' again"}
    tbin, tname = _format_source(root, r["fps"])
    work = tempfile.mkdtemp(prefix="musicedit-", dir=os.path.expanduser("~/.binrunner"))
    try:
        a, b = shutil.copy2(src, os.path.join(work, "source.avb")), shutil.copy2(tbin, os.path.join(work, "template.avb"))
        built = os.path.join(work, bin_name)
        sid = write_bin(a, r["mob_id"], o["frames"], r["audio_tracks"], built, seq, b, tname, o["fade_frames"])
        v = verify(built, sid, r["mob_id"], o["frames"], r["audio_tracks"], o["fade_frames"])
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_id": sid, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {seq} ({len(o['edits'])} edits, {total} frames)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the sequence is in {todo['bin']}"}


def music_edit(project, clip=None, length=None, sequence=None, stage="plan", apply=False, tolerance=1.0, ending="song", bin=None,
               dissolve=2, choice=None, run=None, name=None):
    if stage == "plan":
        if not clip:
            return {"ok": False, "stage": "plan", "refused": "stage='plan' needs clip (the song's clip name in the project)"}
        return plan(project, clip, length, sequence, tolerance, ending, bin, dissolve, choice or 1)
    if stage == "build":
        return build(project, run, apply, choice, name)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
