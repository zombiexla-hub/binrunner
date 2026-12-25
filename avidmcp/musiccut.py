"""music_cut: recut a sequence to a song: a one-minute piece from selects, a string-out or a rough cut.

The song is first brought to the length asked for (music_edit's edits). Then every clip on V1 of the source sequence gets a
share of the time in proportion to its own length, in the same order, and every picture cut lands on a bass hit. Clips that
are left over when there is more footage than time are dropped whole rather than cut below the shortest shot.
A long clip is split about every `shot` seconds, with a punch-in on every second part, so the split is a cut you can see.
vertical=true enlarges landscape clips until they fill a 9:16 frame (the source sequence must already be vertical).

  stage="plan"   the shot list and a preview of the music, in ~/.binrunner/reports/<project>/musiccut_<stamp>/
  stage="build"  apply=true, Avid closed: a new sequence in a NEW bin `_BINRUNNER/BR CUTDOWN <YYMMDD>[.n]` of a duplicate.
The picture segments are copies of the source sequence's own, effects included. The source is never changed."""
from __future__ import annotations
import datetime as dt, glob, json, math, os, re, shutil, subprocess, tempfile, time

import avb
import numpy as np

from . import avbfx, binread, guard, musicedit, musicfit, newbin, papercut, paths, project as proj, seqbuild, store
from .mobid import norm_id

TOOL = "music_cut"
MIN_SHOT_S, HOLD_S = 2.5, 4.6        # shortest shot; a stretch without a bass hit longer than this gets even cut points


def hits_on(song, pieces, fps):
    """[(timeline frame, strength against the song's median)] of the bass hits that play."""
    out, pos = [], 0
    mid = float(np.median(song["strength"])) if song["strength"] else 1.0
    for p in pieces:
        for h, s in zip(song["hits"], song["strength"]):
            f = int(h * fps)
            if p["in"] <= f < p["in"] + p["len"]:
                out.append((pos + f - p["in"], s / (mid or 1.0)))
        pos += p["len"]
    return out


def grid(hits, total, fps):
    """Where a picture cut may fall: the strong hits, and even steps where the bass drops out."""
    pts = {}
    for f, s in hits:
        if s >= 1.0 and 1.5 * fps <= f <= total - 1.5 * fps:
            pts[f] = max(pts.get(f, 0), s)
    marks, out = [0] + sorted(pts) + [total], {0}
    for a, b in zip(marks, marks[1:]):
        if b - a > HOLD_S * fps:
            n = math.ceil((b - a) / (3.1 * fps))
            out |= {a + round((b - a) * k / n) for k in range(1, n)}
        out.add(b)
    out = sorted(out)
    return out, [pts.get(g, 0.0) for g in out]


def lay(lengths, marks, strength, total, shortest):
    """Per clip its (start, end) on the timeline, None when it is left out. Dynamic programme: every clip near its fair
    share, never longer than itself, never shorter than `shortest`, with strong hits preferred."""
    J, I, INF = len(lengths), len(marks), float("inf")
    share = [total * n / sum(lengths) for n in lengths]
    unit = (total / 65) ** 2 / 1700                  # keeps the pull of a hit the same at every length and frame rate
    reward = [unit * min(s, 6.0) * 150 for s in strength]
    reward[-1] = 0.0
    best = [[INF] * I for _ in range(J + 1)]
    back = {}
    best[0][0] = 0.0
    for j in range(J):
        for i in range(I):
            c0 = best[j][i]
            if c0 == INF:
                continue
            c = c0 + share[j] ** 2
            if c < best[j + 1][i]:
                best[j + 1][i] = c; back[j + 1, i] = (i, False)
            for k in range(i + 1, I):
                span = marks[k] - marks[i]
                if span < shortest:
                    continue
                if span > lengths[j]:
                    break
                c = c0 + (span - share[j]) ** 2 - reward[k]
                if c < best[j + 1][k]:
                    best[j + 1][k] = c; back[j + 1, k] = (i, True)
    if best[J][I - 1] == INF:
        return None
    out, i = [None] * J, I - 1
    for j in range(J, 0, -1):
        p, used = back[j, i]
        if used:
            out[j - 1] = (marks[p], marks[i])
        i = p
    return out


def split(a, b, marks, strength, shot, shortest):
    """Cut points inside one clip's stretch, about every `shot` frames, on a hit where there is one."""
    n, cuts = max(1, round((b - a) / shot)), [a]
    for k in range(1, n):
        want = a + (b - a) * k / n
        near = [(abs(m - want) - 6 * min(s, 6.0), m) for m, s in zip(marks, strength)
                if cuts[-1] + shortest <= m <= b - shortest * (n - k) and abs(m - want) <= shot * 0.3]
        m = min(near)[1] if near else round(want)
        if m - cuts[-1] >= shortest and b - m >= shortest:
            cuts.append(m)
    return cuts + [b]


def _fill_percent(path):
    """How far a clip has to be enlarged to fill a 9:16 frame it is fitted into by width: 100 for a vertical clip."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_side_data=rotation:stream_tags=rotate", "-of", "json", path], capture_output=True, text=True)
    st = (json.loads(r.stdout or "{}").get("streams") or [None])[0]
    if not st:
        return None
    w, h = st["width"], st["height"]
    turn = [s.get("rotation") for s in st.get("side_data_list") or [] if "rotation" in s] + [(st.get("tags") or {}).get("rotate")]
    if any(t is not None and abs(int(float(t))) % 180 == 90 for t in turn):
        w, h = h, w
    pct = 100 * (16 / 9) * w / h
    return 100 if pct <= 101 else int(math.ceil(pct / 5) * 5)


def footage(bin_path, mob_id, vertical=False):
    """The clips on V1: [{"n", "start", "len", "clip", "skip", "fill"}]."""
    work = tempfile.mkdtemp(prefix="binrunner-")
    out = []
    try:
        with avb.open(shutil.copy2(bin_path, os.path.join(work, "s.avb"))) as f:
            raw = {str(i.mob.mob_id): i.mob for i in f.content.items}
            seq = next(m for k, m in raw.items() if norm_id(k) == norm_id(mob_id))
            v1 = next(t for t in seq.tracks if t.media_kind == "picture" and t.index == 1)
            for n, (pos, ln, seg) in enumerate(seqbuild.parts(v1)):
                sc = seqbuild.clip_of(seg)
                mob = raw.get(str(sc.mob_id)) if sc is not None else None
                row = {"n": n, "start": pos, "len": ln, "clip": mob.name if mob is not None else "", "mob": str(sc.mob_id) if sc is not None else "",
                       "src_in": int(sc.start_time) if sc is not None else 0, "skip": seqbuild.why_not_trimmable(seg), "fill": 100}
                if vertical and mob is not None and not row["skip"]:
                    files = [m.path for m in binread._media_for(mob, raw) if m.path and not paths.on_network(m.path) and os.path.isfile(m.path)]
                    row["fill"] = next((p for p in map(_fill_percent, files) if p), None)
                out.append(row)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def shots_for(clips, marks, strength, total, fps, shot_s, punch):
    """The shot list, or (None, why)."""
    shortest = round(MIN_SHOT_S * fps)
    use = [c for c in clips if not c["skip"] and c["len"] >= shortest]
    have = sum(c["len"] for c in use)
    if have < total:
        return None, f"only {have / fps:.1f} s of usable footage for {total / fps:.1f} s of music"
    spans = lay([c["len"] for c in use], marks, strength, total, shortest)
    if spans is None:
        return None, "the clips cannot be laid out on this song's hits"
    out, run = [], 0
    for c, sp in zip(use, spans):
        if sp is None:
            continue
        cuts = split(sp[0], sp[1], marks, strength, shot_s * fps, shortest) if punch else list(sp)
        pos = (c["len"] - (sp[1] - sp[0])) // 2                 # the middle of the clip: heads and tails are the weak part
        for a, b in zip(cuts, cuts[1:]):
            run = run + 1 if out and out[-1]["mob"] == c["mob"] else 0       # every second shot in a row of one clip is punched in
            zoom = (c["fill"] or 100) * ((100 + punch) / 100 if run % 2 else 1)
            out.append({"rec": a, "len": b - a, "n": c["n"], "clip": c["clip"], "mob": c["mob"], "offset": pos, "scale": round(zoom)})
            pos += b - a
    return out, None


def plan(project, sequence, clip, length="1:05", tolerance=3.5, vertical=False, punch=40, shot=6.0, bin=None, ending="song"):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    no = lambda why, **k: {"ok": False, "stage": "plan", "refused": why, **k}
    if not 0 <= punch <= 100 or not MIN_SHOT_S * 2 <= shot <= 60:
        return no(f"punch is 0 to 100 percent, shot {MIN_SHOT_S * 2:g} to 60 seconds")
    src, it = seqbuild.find_sequence(root, sequence, bin)
    fps = seqbuild.exact_rate(it["edit_rate"])
    clips = footage(src, it["mob_id"], vertical)
    unknown = sorted({c["clip"] for c in clips if c["fill"] is None})
    m = musicedit.plan(root, clip, length, None, tolerance, ending)
    if not m["ok"]:
        return no("the song: " + m["refused"], lengths_that_work=m.get("lengths_that_work"))
    if abs(m["fps"] - fps) > papercut.RATE_TOL:
        return no(f"the song clip runs at {m['fps']} and the sequence at {fps:.3f} frames a second: link the song again in a project of the sequence's rate")
    mrun = json.load(open(os.path.join(m["run"], "run.json")))
    song = musicfit.analyse(musicedit.song_file(musicedit.find_song(root, clip)[1]), fps)
    why = "no edit of the song could be used"
    for n, o in enumerate(mrun["options"], 1):
        total = sum(p["len"] for p in o["frames"])
        marks, strength = grid(hits_on(song, o["frames"], fps), total, fps)
        shots, why = shots_for(clips, marks, strength, total, fps, shot, punch)
        if shots:
            break
    else:
        return no(why, skipped=[{"clip": c["clip"], "why": c["skip"]} for c in clips if c["skip"]][:10])
    out = os.path.join(newbin.REPORT_DIR, pname, "musiccut_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "source_bin": os.path.relpath(src, root), "sequence": it["name"],
               "mob_id": it["mob_id"], "clips": clips, "shots": shots, "frames": total, "fps": fps, "vertical": vertical,
               "music_run": m["run"], "music_option": n}, open(os.path.join(out, "run.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {it['name']} to {total / fps:.1f} s, {len(shots)} shots", {"run": out})
    on_hit = sum(1 for s in shots[1:] if strength[marks.index(s["rec"])] > 0) if all(s["rec"] in marks for s in shots) else None
    skipped = [{"clip": c["clip"], "why": c["skip"]} for c in clips if c["skip"]]
    return {"ok": True, "stage": "plan", "run": out, "sequence": it["name"], "length": round(total / fps, 2), "shots": len(shots), "cuts_on_a_hit": on_hit,
            "clips_used": len({s["n"] for s in shots}), "clips_in_source": len(clips), "skipped": skipped[:10], "size_unknown": unknown[:10],
            "music": {k: o[k] for k in ("quality", "length", "alike", "preview")},
            "shot_list": [{"at": musicedit._mmss(s["rec"] / fps), "seconds": round(s["len"] / fps, 2), "clip": s["clip"], "scale": s["scale"]} for s in shots],
            "next": "stage='build' with apply=true (Avid closed) writes the cut"}


def write_bin(src, r, mrun, song_bin, out_path, name):
    o = mrun["options"][r["music_option"] - 1]
    with seqbuild.Build(out_path) as b:
        mobs = b.open(src)
        old = mobs[norm_id(r["mob_id"])]
        songs = b.open(song_bin)
        song = songs[norm_id(mrun["mob_id"])]
        segs = [s for _, _, s in seqbuild.parts(next(t for t in old.tracks if t.media_kind == "picture" and t.index == 1))]
        seq = b.clone(old, name)
        rate = seq.edit_rate
        shots = []
        for s in r["shots"]:
            b.carry(mobs, segs[s["n"]])
            c = b.trimmed(segs[s["n"]], s["offset"], s["len"])
            shots.append(avbfx.resize(b.g, b.keep, c, s["scale"], rate) if s["scale"] != 100 else c)
        seq.tracks = [t for t in seq.tracks if t.media_kind not in ("picture", "sound") or t.index == 1 or (t.media_kind == "sound" and t.index == 2)]
        v1 = next(t for t in seq.tracks if t.media_kind == "picture")
        b.lay(seq, v1, shots, rate)
        laid = [v1]
        k = norm_id(str(song.mob_id))
        b.hidden.setdefault(k, song)
        b.carry(songs, song)
        for t in seq.tracks:
            if t.media_kind == "sound" and t.index <= mrun["audio_tracks"]:
                b.lay(seq, t, musicedit.music_parts(b.g, b.keep, song.mob_id, t.index, o["frames"], rate, o["fade_frames"]), rate)
                laid.append(t)
        b.set_length(seq, r["frames"], laid)
        return b.write()[0]


def verify(path, sid, r, mrun):
    out = seqbuild.check(path)
    o = mrun["options"][r["music_option"] - 1]
    m = musicedit.verify(path, sid, mrun["mob_id"], o["frames"], mrun["audio_tracks"], o["fade_frames"])
    clips = {c["n"]: c for c in r["clips"]}
    with avb.open(path) as f:
        seq = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(sid))
        v1 = next(t for t in seq.tracks if t.media_kind == "picture")
        got = []
        for pos, ln, seg in seqbuild.parts(v1):
            sc = seqbuild.clip_of(seg)
            got.append((pos, ln, norm_id(str(sc.mob_id)), int(sc.start_time), int(sc.length), avbfx.scale_of(seg) if ln else 0))
        want = [(s["rec"], s["len"], norm_id(clips[s["n"]]["mob"]), clips[s["n"]]["src_in"] + s["offset"], s["len"]) for s in r["shots"]]
    bad = [f"shot {n}: {g} instead of {w}" for n, (g, w) in enumerate(zip([g[:5] for g in got], want), 1) if g != w]
    bad += [f"shot {n}: scale {g[5]}" for n, (g, s) in enumerate(zip(got, r["shots"]), 1) if s["scale"] != 100 and g[5] != s["scale"]]
    if len(got) != len(want):
        bad.append(f"{len(got)} shots instead of {len(want)}")
    out["readback_mismatches"] = bad[:10] + m["readback_mismatches"]
    out["ok"] = out["ok"] and not out["readback_mismatches"]
    return out


def build(project, run=None, apply=False, name=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "musiccut", run)
    r = json.load(open(os.path.join(run, "run.json")))
    mrun = json.load(open(os.path.join(r["music_run"], "run.json")))
    o = mrun["options"][r["music_option"] - 1]
    tag, bin_name, dest = newbin.next_name(root, "BR CUTDOWN", dt.datetime.now().strftime("%y%m%d"))
    label = name or re.sub(r"_BR$", "", r["sequence"])
    seq = f"{label}_{round(r['frames'] / r['fps'])}s_{tag}_BR"
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "sequence": seq, "clip": r["sequence"], "shots": len(r["shots"]),
            "length": round(r["frames"] / r["fps"], 2), "song": mrun["clip"], "quality": o["quality"]}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the cut")
    src, song_bin = os.path.join(root, r["source_bin"]), os.path.join(root, mrun["source_bin"])
    if [dict(c, fill=0) for c in footage(src, r["mob_id"])] != [dict(c, fill=0) for c in r["clips"]]:
        return {"ok": False, "stage": "build", "refused": "the source sequence changed since this plan was made: run stage='plan' again"}
    if musicedit.changed(song_bin, mrun):
        return {"ok": False, "stage": "build", "refused": "the music clip changed since this plan was made: run stage='plan' again"}
    work = tempfile.mkdtemp(prefix="musiccut-", dir=os.path.expanduser("~/.binrunner"))
    try:
        built = os.path.join(work, bin_name)
        sid = write_bin(src, r, mrun, song_bin, built, seq)
        v = verify(built, sid, r, mrun)
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_id": sid, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {seq} ({len(r['shots'])} shots)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the cut is in {todo['bin']}"}


def music_cut(project, sequence=None, clip=None, length="1:05", stage="plan", apply=False, tolerance=3.5, vertical=False, punch=40,
              shot=6.0, bin=None, ending="song", run=None, name=None):
    if stage == "plan":
        if not sequence or not clip:
            return {"ok": False, "stage": "plan", "refused": "stage='plan' needs sequence (the footage, in order) and clip (the song)"}
        return plan(project, sequence, clip, length, tolerance, vertical, punch, shot, bin, ending)
    if stage == "build":
        return build(project, run, apply, name)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
