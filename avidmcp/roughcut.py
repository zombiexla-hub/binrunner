"""rough_cut: a first cleaning pass over a string-out or a day's footage in a sequence.

Every clip on V1 is looked at (footage.py): stretches where the camera shakes are taken out and, when a subject is named,
stretches where it is not in frame. What is left is closed up on all tracks, so sound stays in sync with its picture.

  stage="plan"   what would stay and go, clip by clip, in ~/.binrunner/reports/<project>/roughcut_<stamp>/
  stage="build"  apply=true, Avid closed: a new sequence in a NEW bin `_BINRUNNER/BR ROUGHCUT <YYMMDD>[.n]` of a duplicate.
The source sequence is never changed, so anything taken out is still there."""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, tempfile, time

import avb

from . import binread, cutwalk, footage, guard, mediaindex, newbin, papercut, paths, picture, project as proj, seqbuild, store
from .mobid import norm_id

TOOL = "rough_cut"
WAIT_S = 40            # more work than this runs in the background


def look(bin_path, mob_id):
    """The clips on V1 with their media: [{"n", "start", "len", "clip", "mob", "src_in", "media", "why_whole"}]."""
    work, out, lk, probes = tempfile.mkdtemp(prefix="binrunner-"), [], None, {}
    try:
        with avb.open(shutil.copy2(bin_path, os.path.join(work, "s.avb"))) as f:
            raw = {str(i.mob.mob_id): i.mob for i in f.content.items}
            seq = next(m for k, m in raw.items() if norm_id(k) == norm_id(mob_id))
            v1 = next(t for t in seq.tracks if t.media_kind == "picture" and t.index == 1)
            for n, (pos, ln, seg) in enumerate(seqbuild.parts(v1)):
                sc = seqbuild.clip_of(seg)
                mob = raw.get(str(sc.mob_id)) if sc is not None else None
                row = {"n": n, "start": pos, "len": ln, "clip": mob.name if mob is not None else "", "mob": str(sc.mob_id) if sc is not None else "",
                       "src_in": int(sc.start_time) if sc is not None else 0, "media": None, "why_whole": seqbuild.why_not_trimmable(seg)}
                if mob is not None and not row["why_whole"]:
                    media = [{"kind": m.kind, "path": m.path, "media_mob_id": m.media_mob_id} for m in binread._media_for(mob, raw)]
                    lk = mediaindex.lookup_all() if lk is None and any(m["kind"] == "managed" for m in media) else lk
                    path, kind, _ = picture.pick_media([{"media": media}], lk or {}, probes)
                    row["media"] = path if kind == "video" else None
                    row["why_whole"] = None if row["media"] else ("a still" if kind else "its media is not on this Mac")
                elif not row["why_whole"]:
                    row["why_whole"] = "its clip is not in this bin"
                out.append(row)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def keep_in(row, fps, subject, steady, min_piece):
    """[(start, end)] in frames from the clip's start in the sequence, and why the rest goes."""
    a, z = row["src_in"] / fps, (row["src_in"] + row["len"]) / fps
    spans, why = [(a, z)], {}
    if subject:
        seen = footage.subject_spans(footage.subject_scores(row["media"], subject), z)
        spans = [(max(a, x), min(z, y)) for x, y in seen if min(z, y) > max(a, x)]
        why["no_subject_s"] = round(z - a - sum(y - x for x, y in spans), 1)
    if steady:
        calm = footage.without(spans, footage.shaky(row["media"]))
        why["shaky_s"] = round(sum(y - x for x, y in spans) - sum(y - x for x, y in calm), 1)
        spans = calm
    out = []
    for x, y in spans:
        lo, hi = max(0, round((x - a) * fps)), min(row["len"], round((y - a) * fps))
        if hi - lo >= min_piece * fps or (lo == 0 and hi == row["len"]):
            out.append((lo, hi))
    return out, why


def plan(project, sequence, subject=None, steady=True, min_piece=1.0, bin=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    if not subject and not steady:
        return {"ok": False, "stage": "plan", "refused": "nothing to look for: name a subject, or leave steady on"}
    if not 0.2 <= min_piece <= 30:
        return {"ok": False, "stage": "plan", "refused": "min_piece is 0.2 to 30 seconds"}
    src, it = seqbuild.find_sequence(root, sequence, bin)
    fps = seqbuild.exact_rate(it["edit_rate"])
    clips, ranges, rows = look(src, it["mob_id"]), [], []
    files = sorted({c["media"] for c in clips if c["media"]})
    todo = footage.waiting(files, subject, steady)
    if footage.scanning() or todo and (subject or sum(s for _, s in todo) > WAIT_S):       # the subject model never loads into the server
        if not footage.scanning():
            footage.start([f for f in files if f in {t[0] for t in todo}], subject, steady)
        first = {"download": "the first subject test downloads the OWLv2 model from Hugging Face (about 620 MB), once"} if subject and not footage.model_here() else {}
        return {"ok": True, "stage": "scan", "running": True, **first, "files_left": len({t[0] for t in todo}), "estimate_min": max(1, round(sum(s for _, s in todo) / 60)),
                "next": "the footage is being looked at in the background: call stage='plan' again when it is done (what is finished is kept)"}
    for c in clips:
        kept, why = [(0, c["len"])], {}
        if c["why_whole"]:
            why = {"kept_whole": c["why_whole"]}
        else:
            try:
                kept, why = keep_in(c, fps, subject, steady, min_piece)
            except (RuntimeError, OSError) as e:
                if "optional extra" in str(e):
                    return {"ok": False, "stage": "plan", "refused": str(e)}
                why = {"kept_whole": str(e)[:160]}
        ranges += [(c["start"] + a, c["start"] + b) for a, b in kept]
        rows.append({"clip": c["clip"], "seconds": round(c["len"] / fps, 1), "kept": round(sum(b - a for a, b in kept) / fps, 1), "pieces": len(kept), **why})
    total = sum(b - a for a, b in ranges)
    if not ranges:
        return {"ok": False, "stage": "plan", "refused": "nothing in this sequence passes: no steady stretch" + (f" that shows {subject!r}" if subject else ""), "clips": rows[:40]}
    out = os.path.join(newbin.REPORT_DIR, pname, "roughcut_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "source_bin": os.path.relpath(src, root), "sequence": it["name"],
               "mob_id": it["mob_id"], "subject": subject, "steady": steady, "min_piece": min_piece, "fps": fps, "source_frames": it["length"],
               "clips": clips, "rows": rows, "ranges": ranges, "frames": total}, open(os.path.join(out, "run.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {it['name']} {it['length'] / fps:.0f} s to {total / fps:.0f} s", {"run": out})
    return {"ok": True, "stage": "plan", "run": out, "sequence": it["name"], "source_length": round(it["length"] / fps, 1), "length": round(total / fps, 1),
            "clips": len(clips), "clips_kept": sum(1 for r in rows if r["pieces"]), "pieces": len(ranges),
            "dropped": [r for r in rows if not r["pieces"]][:40], "kept": [r for r in rows if r["pieces"]][:60],
            "next": "stage='build' with apply=true (Avid closed) writes the cut; the source sequence stays as it is"}


def write_bin(src, r, out_path, name):
    with seqbuild.Build(out_path) as b:
        mobs = b.open(src)
        old = mobs[norm_id(r["mob_id"])]
        b.carry(mobs, old)
        seq = b.clone(old, name)
        rate, laid = seq.edit_rate, []
        for t, o in zip(seq.tracks, old.tracks):
            if t.media_kind in ("picture", "sound"):
                b.lay(seq, t, b.cut_out(o, r["ranges"], rate), rate)
                laid.append(t)
        b.set_length(seq, r["frames"], laid)
        return b.write()[0]


def verify(path, sid, src, r):
    """Every frame of every track has to play what the source plays at that point."""
    out = seqbuild.check(path)
    was, now = cutwalk.walk(src, r["mob_id"]), cutwalk.walk(path, sid)

    def expected():
        for u in was["uses"]:
            pos = 0
            for a, z in r["ranges"]:
                lo, hi = max(a, u["rec"]), min(z, u["rec"] + u["len"])
                if hi > lo:
                    yield (u["track"], pos + lo - a, hi - lo, norm_id(u["mob"]), u["src_in"] + lo - u["rec"])
                pos += z - a
    want = sorted(expected())
    got = sorted((u["track"], u["rec"], u["len"], norm_id(u["mob"]), u["src_in"]) for u in now["uses"])
    out["readback_mismatches"] = [] if want == got else [f"{len(got)} pieces read back, {len(want)} planned; first difference "
                                                        f"{next(((g, w) for g, w in zip(got, want) if g != w), 'at the end')}"]
    out["ok"] = out["ok"] and want == got
    return out


def build(project, run=None, apply=False, name=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "roughcut", run)
    r = json.load(open(os.path.join(run, "run.json")))
    tag, bin_name, dest = newbin.next_name(root, "BR ROUGHCUT", dt.datetime.now().strftime("%y%m%d"))
    seq = f"{name or re.sub(r'_BR$', '', r['sequence'])}_ROUGHCUT_{tag}_BR"
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "sequence": seq, "clip": r["sequence"], "pieces": len(r["ranges"]),
            "length": round(r["frames"] / r["fps"], 1), "source_length": round(r["source_frames"] / r["fps"], 1)}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the rough cut")
    src = os.path.join(root, r["source_bin"])
    if look(src, r["mob_id"]) != r["clips"]:
        return {"ok": False, "stage": "build", "refused": "the source sequence changed since this plan was made: run stage='plan' again"}
    work = tempfile.mkdtemp(prefix="roughcut-", dir=os.path.expanduser("~/.binrunner"))
    try:
        built = os.path.join(work, bin_name)
        sid = write_bin(src, r, built, seq)
        v = verify(built, sid, src, r)
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_id": sid, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {seq} ({len(r['ranges'])} pieces)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the cut is in {todo['bin']}"}


def rough_cut(project, sequence=None, subject=None, steady=True, stage="plan", apply=False, min_piece=1.0, bin=None, run=None, name=None):
    if stage == "plan":
        if not sequence:
            return {"ok": False, "stage": "plan", "refused": "stage='plan' needs sequence (the string-out or selects to clean)"}
        return plan(project, sequence, subject, steady, min_piece, bin)
    if stage == "build":
        return build(project, run, apply, name)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build)"}
