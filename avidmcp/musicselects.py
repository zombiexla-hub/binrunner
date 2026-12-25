"""music_selects: a playlist or selects from the music in a project, as one sequence to listen through and pull from.

Every song is listened to once and gets a tempo (bpm) and an energy: low, mid or high, measured against the other songs in
the same call. The songs that fit what was asked for are put in order and strung together on A1 and A2.

  kind="playlist"  whole songs, one after the other
  kind="selects"   the best stretch of every song: `parts` = peak (the fullest passage), open (its start), end (its ending)

  stage="plan"   the list, as a CSV too, and for selects one preview WAV, in ~/.binrunner/reports/<project>/musicsel_<stamp>/.
                 A big library takes more than one call: what was heard is kept, call again to go on.
  stage="build"  apply=true, Avid closed: the sequence in a NEW bin `_BINRUNNER/BR MUSIC PLAYLIST|SELECTS <YYMMDD>[.n]`."""
from __future__ import annotations
import csv, datetime as dt, json, os, re, shutil, tempfile, time, wave

import avb
import numpy as np

from . import binread, footage, guard, musicedit, musicfit, newbin, papercut, paths, project as proj, seqbuild, store
from .mobid import norm_id

TOOL = "music_selects"
KINDS = ("playlist", "selects")
PARTS = ("open", "peak", "end")
ORDERS = ("bin", "name", "bpm", "energy")
LEVELS = ("low", "mid", "high")
BUDGET_S = 75                                  # of listening per call
HOP = 256                                      # samples per step of the pulse


def tempo(pulse):
    """Beats per minute from the song's rhythm, 60 to 180; None when it has no steady beat."""
    x = np.asarray(pulse, float)
    x = x - x.mean()
    if len(x) < 400 or not x.any():
        return None
    n = 1 << (2 * len(x) - 1).bit_length()
    ac = np.fft.irfft(np.abs(np.fft.rfft(x, n)) ** 2)[:len(x) // 2]
    ac = ac / ac[0]
    dt_ = HOP / musicfit.SR
    bpm = np.arange(60, 180.25, 0.25)
    at = lambda k: np.interp(k * 60 / bpm / dt_, np.arange(len(ac)), ac)
    score = (at(1) + at(2) + at(4)) / 3 * np.exp(-0.5 * (np.log2(bpm / 115) / 0.9) ** 2)
    k = int(score.argmax())
    return round(float(bpm[k]), 1) if score[k] > 0.05 else None


def listen(path):
    x = musicfit.decode(path)
    if len(x) < musicfit.SR * 8:
        raise ValueError("shorter than 8 seconds")
    step = musicfit.SR // 10
    y = x[:len(x) // step * step].reshape(-1, step).astype(np.float64)
    rms = np.sqrt((y ** 2).mean(axis=1))
    if rms.max() <= 0:
        raise ValueError("the file is silent")
    on = np.where(rms > 0.01 * rms.max())[0]
    hits, strength = musicfit.hits_in(x)
    pulse = musicfit._pulse(x)
    return {"start": float(on[0] / 10), "end": float(min(len(x) / musicfit.SR, on[-1] / 10 + 0.75)), "bpm": tempo(pulse),
            "loud": round(float(20 * np.log10(np.sqrt((rms[on] ** 2).mean()))), 2), "busy": round(float(np.mean(pulse)), 5),
            "beats": round(len(hits) / (len(x) / musicfit.SR), 3), "rms": [round(float(v), 5) for v in rms],
            "hits": [float(h) for h, s in zip(hits, strength) if s >= np.median(strength)]}


def energies(heard):
    """{song: 0..1}: where it stands among the songs heard, by loudness, by how much new sound arrives and by its hits."""
    keys = list(heard)
    if len(keys) < 2:
        return {k: 0.5 for k in keys}
    total = np.zeros(len(keys))
    for f in ("loud", "busy", "beats"):
        v = np.array([heard[k][f] for k in keys])
        total += np.array([(v < a).sum() + ((v == a).sum() - 1) / 2 for a in v]) / (len(keys) - 1)
    return dict(zip(keys, (total / 3).tolist()))


def level_of(e):
    return LEVELS[min(2, int(e * 3))]


def stretch(song, part, seconds):
    """(in, out) of the open, peak or end of a song; the peak starts on a hit."""
    a, z = song["start"], song["end"]
    if z - a <= seconds:
        return a, z
    if part == "open":
        return a, a + seconds
    if part == "end":
        return z - seconds, z
    r = np.concatenate([[0], np.cumsum(np.square(song["rms"]))])
    n = int(seconds * 10)
    starts = [h for h in song["hits"] if a <= h <= z - seconds] or list(np.arange(a, z - seconds, 0.5)) or [a]
    val = lambda s: r[min(len(r) - 1, int(s * 10) + n)] - r[int(s * 10)]
    best = max(map(val, starts))
    s = next(s for s in starts if val(s) >= 0.98 * best)               # the first time it gets there
    return s, s + seconds


def bpm_range(v):
    if v is None:
        return None
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(\d+(?:\.\d+)?))?\s*", str(v))
    if not m:
        raise ValueError(f"bpm {v!r}: give one tempo (120) or a range (110-130)")
    lo = float(m[1])
    lo, hi = (lo - 4, lo + 4) if m[2] is None else (lo, float(m[2]))
    if hi < lo:
        raise ValueError(f"bpm {v!r}: the range runs backwards")
    return lo, hi


def _list(v):
    return [p.strip() for p in v.split(",") if p.strip()] if isinstance(v, str) else list(v or [])


def pick(rows, bpm=None, energy=None, order="bin", count=None):
    """The rows that fit, in order."""
    rng = bpm_range(bpm)
    rows = [r for r in rows if (rng is None or (r["bpm"] and rng[0] <= r["bpm"] <= rng[1])) and (not energy or r["energy"] in energy)]
    if order == "name":
        rows.sort(key=lambda r: r["song"].lower())
    elif order == "bpm":
        rows.sort(key=lambda r: (r["bpm"] is None, r["bpm"] or 0))
    elif order == "energy":
        rows.sort(key=lambda r: r["score"])
    return rows[:count] if count else rows


def lay_out(rows, kind, parts, seconds, fps, gap):
    """One row per piece of music in the sequence, in frames."""
    out, pos, g = [], 0, int(round(gap * fps))
    for r in rows:
        done = []
        for part in (parts if kind == "selects" else ["whole"]):
            a, z = (r["heard"]["start"], r["heard"]["end"]) if part == "whole" else stretch(r["heard"], part, seconds)
            fa, fz = int(a * fps), min(int(round(z * fps)), r["clip_frames"])
            if fz - fa < fps or any(min(fz, y) - max(fa, x) > (fz - fa) / 2 for x, y in done):      # mostly the same music again
                continue
            done.append((fa, fz))
            pos += g if out else 0
            ends = fz >= int(r["heard"]["end"] * fps) - 1                   # its own ending needs no fade
            out.append({**{k: r[k] for k in ("song", "song_bin", "song_id", "source", "audio_tracks", "media", "bpm", "energy")}, "part": part,
                        "rec": pos, "in": fa, "len": fz - fa, "fade": 0 if ends else min(int(round(fps)), (fz - fa) // 4)})
            pos += fz - fa
    return out


def preview(items, fps, path):
    sr, pos = 48000, 0
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
        one = path + ".part.wav"
        for i in items:
            w.writeframes(bytes(4 * max(0, int(round(i["rec"] / fps * sr)) - pos)))
            musicfit.render(i["media"], [{"in": i["in"], "len": i["len"], "dissolve": 0}], fps, one, i["fade"])
            with wave.open(one) as p:
                w.writeframes(p.readframes(p.getnframes()))
            pos = w.tell()
        if os.path.exists(one):
            os.remove(one)


def clock(frames, fps):
    s = int(frames / fps)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def plan(project, kind="selects", songs_bin=None, songs=None, match=None, bpm=None, energy=None, order="bin", count=None, parts=None,
         seconds=20.0, gap=1.0):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    no = lambda why, **k: {"ok": False, "stage": "plan", "refused": why, **k}
    parts, energy, words = _list(parts) or ["peak"], _list(energy), [w.lower() for w in _list(match)]
    if kind not in KINDS:
        return no(f"kind is one of {', '.join(KINDS)}")
    if not songs_bin and not songs:
        return no("name the bin the music is in (songs_bin), or the songs")
    if [p for p in parts if p not in PARTS] or [e for e in energy if e not in LEVELS] or order not in ORDERS:
        return no(f"parts: {', '.join(PARTS)}; energy: {', '.join(LEVELS)}; order: {', '.join(ORDERS)}")
    if not 3 <= float(seconds) <= 600 or not 0 <= float(gap) <= 30 or (count is not None and int(count) < 1):
        return no("seconds is 3 to 600, gap 0 to 30, count 1 or more")
    try:
        bpm_range(bpm)
    except ValueError as e:
        return no(str(e))
    if songs:
        clips = [musicedit.find_song(root, s, songs_bin) for s in ([songs] if isinstance(songs, str) else songs)]
    else:
        p = proj.resolve_bin(root, songs_bin)
        clips = [(p, i) for i in binread.read_bin(p, with_media=True).to_dict()["items"] if i["kind"] == "clip" and i["audio_tracks"] and not i["video_tracks"]]
    clips = [c for c in clips if not words or any(w in c[1]["name"].lower() for w in words)]
    clips = list({i["mob_id"]: (p, i) for p, i in clips}.values())
    if not clips:
        return no("no music there" + (f" with {match!r} in its name" if words else ""))
    rates = [round(seqbuild.exact_rate(i["edit_rate"]), 3) for _, i in clips]
    fps = max(set(rates), key=rates.count)
    heard, info, skipped = {}, {}, []
    for n, ((p, it), rate) in enumerate(zip(clips, rates)):
        if rate != fps:
            skipped.append({"song": it["name"], "why": f"the clip runs at {rate}, most of this music at {fps}: one sequence has one rate"}); continue
        if n and time.time() - t0 > BUDGET_S:
            return {"ok": True, "stage": "plan", "done": False, "heard": n, "of": len(clips),
                    "next": "still listening: call plan again with the same settings, it goes on where it stopped"}
        try:
            media = paths.check_read(musicedit.song_file(it))
            heard[it["mob_id"]] = footage._cached(media, "listen1", lambda: listen(media))
            info[it["mob_id"]] = (p, it, media)
        except (OSError, RuntimeError, ValueError) as e:
            skipped.append({"song": it["name"], "why": str(e)[:160]})
    score = energies(heard)
    rows = [{"song": it["name"], "song_bin": os.path.relpath(p, root), "song_id": k, "source": musicedit._stamp(it), "clip_frames": it["length"],
             "audio_tracks": min(2, it["audio_tracks"]), "media": media, "bpm": heard[k]["bpm"], "energy": level_of(score[k]), "score": score[k],
             "heard": heard[k]} for k, (p, it, media) in info.items()]
    chosen = pick(rows, bpm, energy, order, int(count) if count else None)
    if not chosen:
        return no("no song fits that", heard=[{k: r[k] for k in ("song", "bpm", "energy")} for r in rows][:60], skipped=skipped)
    exact = seqbuild.exact_rate(fps)
    items = lay_out(chosen, kind, parts, float(seconds), exact, float(gap))
    if not items:
        return no("those songs are too short", skipped=skipped)
    total = items[-1]["rec"] + items[-1]["len"]
    out = os.path.join(newbin.REPORT_DIR, pname, "musicsel_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    table = [{"at": clock(i["rec"], exact), "song": i["song"], "part": i["part"], "from": clock(i["in"], exact), "length": clock(i["len"], exact),
              "bpm": i["bpm"], "energy": i["energy"]} for i in items]
    sheet = os.path.join(out, f"{kind}.csv")
    with open(sheet, "w", newline="") as f:
        w = csv.DictWriter(f, list(table[0])); w.writeheader(); w.writerows(table)
    wav = os.path.join(out, "selects.wav") if kind == "selects" else None
    if wav:
        preview(items, exact, wav)
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "kind": kind, "fps": exact, "frames": total, "items": items},
              open(os.path.join(out, "run.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {kind}, {len(chosen)} songs", {"run": out})
    return {"ok": True, "stage": "plan", "done": True, "run": out, "kind": kind, "songs_heard": len(heard), "songs": len(chosen), "length": clock(total, exact),
            "music": table[:80], "sheet": sheet, "preview": wav, "skipped": skipped,
            "note": "energy compares the songs of this call with each other; a tempo can read as half or double",
            "next": "stage='build' with apply=true (Avid closed) writes the sequence in a new bin"}


def write_bin(root, r, out_path, name, tbin, tname):
    with seqbuild.Build(out_path) as b:
        tm = next(m for m in b.open(tbin).values() if m.name == tname and m.mob_type == "CompositionMob")
        seq = b.clone(tm, name)
        seq.tracks = [t for t in seq.tracks if (t.media_kind, t.index) in papercut.WANT or t.media_kind == "timecode"]
        rate, laid = seq.edit_rate, []
        for i in r["items"]:
            mobs = b.open(os.path.join(root, i["song_bin"]))
            song = mobs[norm_id(i["song_id"])]
            b.hidden.setdefault(norm_id(i["song_id"]), song)
            b.carry(mobs, song)
        for t in seq.tracks:
            if t.media_kind != "sound":
                continue
            comps, pos = [], 0
            for i in r["items"]:
                if i["rec"] > pos:
                    comps.append(b.filler("sound", i["rec"] - pos, rate))
                song = b.hidden[norm_id(i["song_id"])]
                comps += musicedit.music_parts(b.g, b.keep, song.mob_id, min(t.index, i["audio_tracks"]), [{"in": i["in"], "len": i["len"], "dissolve": 0}], rate, i["fade"])
                pos = i["rec"] + i["len"]
            b.lay(seq, t, comps, rate)
            laid.append(t)
        b.set_length(seq, r["frames"], laid)
        for o in papercut._walk(seq):
            a = o.property_data.get("attributes") if hasattr(o, "property_data") else None
            if a is not None and "_TMP_CRM" in a:                          # the template's own markers
                a.pop("_TMP_CRM"); b.keep(a)
            b.keep(o)
        return b.write()[0]


def verify(path, sid, r):
    out, bad = seqbuild.check(path), []
    with avb.open(path) as f:
        seq = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(sid))
        sound = {t.index: t for t in seq.tracks if t.media_kind == "sound"}
        if set(sound) != {1, 2} or int(seq.length) != r["frames"]:
            bad.append("the sequence does not have A1 and A2 at the planned length")
        for n, t in sound.items():
            got = [(at, ln, int(x.start_time), int(x.track_id), norm_id(str(x.mob_id))) for at, ln, x in seqbuild.parts(t)]
            want = [(i["rec"], i["len"], i["in"], min(n, i["audio_tracks"]), norm_id(i["song_id"])) for i in r["items"]]
            fades = [int(x.length) for x in t.component.components if type(x).__name__ == "TransitionEffect"]
            if got != want or fades != [i["fade"] for i in r["items"] if i["fade"]]:
                bad.append(f"A{n} does not read back as planned")
    out["readback_mismatches"] = bad
    out["ok"] = out["ok"] and not bad
    return out


def build(project, run=None, apply=False, name=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "musicsel", run)
    r = json.load(open(os.path.join(run, "run.json")))
    tag, bin_name, dest = newbin.next_name(root, f"BR MUSIC {r['kind'].upper()}", dt.datetime.now().strftime("%y%m%d"))
    label = re.sub(r"[^A-Za-z0-9]+", "-", name or f"MUSIC-{r['kind']}").strip("-").upper()[:40]
    seq = f"{label}_{tag}_BR"
    todo = {"ok": True, "stage": "build", "run": run, "kind": r["kind"], "bin": os.path.relpath(dest, root), "sequence": seq,
            "songs": len({i["song_id"] for i in r["items"]}), "length": clock(r["frames"], r["fps"])}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the music")
    for i in {i["song_id"]: i for i in r["items"]}.values():
        if musicedit.changed(os.path.join(root, i["song_bin"]), {"mob_id": i["song_id"], "source": i["source"]}):
            return {"ok": False, "stage": "build", "refused": f"{i['song']} changed since this plan was made: run stage='plan' again"}
    tbin, tname = musicedit._format_source(root, r["fps"])
    work = tempfile.mkdtemp(prefix="musicsel-", dir=os.path.expanduser("~/.binrunner"))
    try:
        built = os.path.join(work, bin_name)
        sid = write_bin(root, r, built, seq, tbin, tname)
        v = verify(built, sid, r)
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_id": sid, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {seq} ({todo['songs']} songs)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the sequence is in {todo['bin']}"}


def music_selects(project, kind="selects", songs_bin=None, songs=None, match=None, bpm=None, energy=None, order="bin", count=None,
                  parts=None, seconds=20.0, gap=1.0, stage="plan", apply=False, run=None, name=None):
    if stage == "plan":
        return plan(project, kind, songs_bin, songs, match, bpm, energy, order, count, parts, seconds, gap)
    if stage == "build":
        return build(project, run, apply, name)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
