"""notes_in (Phase 2, Day AE): network/producer notes -> locators on a Binrunner COPY of the cut + a notes
checklist per version; on the next version, which notes the cut actually addressed.

  parse      plain text (email / doc / Frame.io-style "TC  note" lines) -> notes: global, timed, untimed
  plan       which sequence, where each locator lands (frame), colour, what is placed approximately
  apply      DuplicateBinItems (new mob id: the original is never marked) -> MoveBinItems into
             'BR NOTES <date>' -> rename -> AddMarkers -> verify with GetMarkers, original's markers unchanged
  followup   compare the noted cut with a later version from the bin FILES: at each note, is the material
             still there / unchanged? (OPEN) or gone / changed? (ADDRESSED?) — evidence, not a verdict

Locator colours follow the house key: notes take an OPEN colour (bible locator_colors), never one of the
editor's working colours. Timed notes = Blue, approximately placed ones = White (defaults).
"""
import datetime as dt, json, os, re, time

from . import binread, bible as biblemod, project as proj, store, paths
from .mobid import api_id, norm_id

TC_RX = re.compile(r"^\s*(?:@\s*)?((?:\d{1,2}:)?\d{1,2}:\d{2}(?::\d{2})?)\s*[-–—:]?\s+(.+)$")
GLOBAL_RX = re.compile(r"^\s*(\d{1,2})[.)]\s+(.+)$")
KIND = [("cut", r"\b(lose|cut|remove|drop|trim|kill)\b"), ("music", r"\b(cue|music|song|track)\b"),
        ("swap", r"\b(switch|swap|replace|instead|different)\b"), ("add", r"\b(add|see|need|include|insert)\b")]
SKIP_RX = re.compile(r"^(hi|hey|thanks|thank you|best|cheers|appreciate|my three|specific notes|-+)\b", re.I)


def tc_to_frames(tc, fps=25):
    parts = [int(x) for x in tc.split(":")]
    if len(parts) == 2:            # M:SS
        h, m, s, f = 0, parts[0], parts[1], 0
    elif len(parts) == 3:          # H:MM:SS
        h, m, s, f = parts[0], parts[1], parts[2], 0
    else:                          # HH:MM:SS:FF
        h, m, s, f = parts
    return ((h * 60 + m) * 60 + s) * fps + f


def frames_to_tc(n, fps=25):
    s, f = divmod(int(n), fps)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def _kind(text):
    for k, rx in KIND:
        if re.search(rx, text, re.I):
            return k
    return "note"


def parse(text, fps=25):
    """-> [{id, scope: global|timed|untimed, tc, frame, text, kind}] in the order given."""
    notes, mode, last_timed = [], "global", None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or SKIP_RX.match(line) or (len(line.split()) < 4 and not TC_RX.match(line)):
            if re.match(r"^specific", line, re.I):
                mode = "specific"
            continue
        m = TC_RX.match(line)
        if m and not GLOBAL_RX.match(line):
            mode = "specific"
            fr = tc_to_frames(m.group(1), fps)
            n = {"scope": "timed", "tc": m.group(1), "frame": fr, "text": m.group(2).strip()}
            last_timed = n
        elif mode == "global" and GLOBAL_RX.match(line):
            n = {"scope": "global", "tc": None, "frame": None, "text": GLOBAL_RX.match(line).group(2).strip()}
        elif mode == "specific":
            # no timecode of its own: anchor just after the previous timed note, flagged approximate
            n = {"scope": "untimed", "tc": None, "frame": (last_timed["frame"] + fps) if last_timed else None,
                 "anchor": f"after the {last_timed['tc']} note" if last_timed else "start", "text": line}
        else:
            continue
        n["kind"] = _kind(n["text"])
        notes.append(n)
    for i, n in enumerate(notes, 1):
        n["id"] = f"N{i:02d}"
    return notes


# ---------------------------------------------------------------- sequence geometry (bin FILE, pyavb)
def _segments(component, pos=0, depth=0):
    """Flatten one track: [(record_start, length, mob_id, source_start)] for SourceClips (effects -> first input)."""
    out = []
    if component is None or depth > 12:
        return out
    name = type(component).__name__
    pd = getattr(component, "property_data", {}) or {}
    if name == "Sequence":
        p = pos
        for c in pd.get("components") or []:
            cn = type(c).__name__
            ln = int((c.property_data.get("length") if hasattr(c, "property_data") else 0) or getattr(c, "length", 0) or 0)
            if "Transition" in cn:          # Avid TransitionEffect: overlaps its neighbours
                p -= ln
                continue
            if cn != "Filler":
                out += _segments(c, p, depth + 1)
            p += ln
        return out
    if name == "SourceClip":
        mid = str(pd.get("mob_id") or "")
        if mid and not mid.endswith("00000000.00000000.00000000"):
            out.append((pos, int(component.length or 0), norm_id(mid), int(pd.get("start_time") or 0)))
        return out
    # an effect / selector (TrackEffect, PanVolumeEffect, MotionEffect, Selector...): the span is the effect's,
    # the material is its first real input
    ln = int(pd.get("length") or 0)
    for sc in binread._source_clips(component):
        mid = str(sc.property_data.get("mob_id") or "")
        if mid and not mid.endswith("00000000.00000000.00000000"):
            out.append((pos, ln or int(sc.length or 0), norm_id(mid), int(sc.property_data.get("start_time") or 0)))
            break
    return out


def sequence_map(bin_path, name=None, mob_id=None):
    """{'name','mob_id','length','tc_start','tracks': {label: [segments]}} for one sequence in a bin file."""
    import avb, shutil, tempfile
    paths.check_read(bin_path)
    tmp = tempfile.mkdtemp(prefix="binrunner-")
    c = os.path.join(tmp, "s.avb")
    shutil.copy2(bin_path, c)
    try:
        with avb.open(c) as f:
            for bi in f.content.items:
                m = bi.mob
                if not bi.user_placed or binread._kind(m) != "sequence":
                    continue
                if (name and m.name != name) or (mob_id and norm_id(m.mob_id) != norm_id(mob_id)):
                    continue
                tracks, tc0, nv, na = {}, 0, 0, 0
                tc_drop, tc_fps = False, None
                for t in m.tracks:
                    kind = str(getattr(t, "media_kind", "") or "")
                    comp = t.component
                    if kind == "timecode":
                        for x in (getattr(comp, "property_data", {}).get("components") or [comp]):
                            if type(x).__name__ == "Timecode":
                                tc0 = int(x.start or 0)
                                pdx = getattr(x, "property_data", {}) or {}
                                # OMF TCCP flags bit 0 = drop frame (pyavb leaves it undecoded: "drop ??").
                                # UNVERIFIED on a known-DF Avid sequence (none on the M4 as of 2026-11-07).
                                tc_drop = bool(int(pdx.get("flags") or 0) & 1)
                                tc_fps = pdx.get("fps") or pdx.get("frames_per_second")
                        continue
                    if kind == "picture":
                        nv += 1; label = f"V{nv}"
                    elif kind == "sound":
                        na += 1; label = f"A{na}"
                    else:
                        continue
                    tracks[label] = _segments(comp)
                return {"name": m.name, "mob_id": str(m.mob_id), "length": int(m.length or 0), "tc_start": tc0,
                        "tc_drop": tc_drop, "tc_fps": tc_fps, "tracks": tracks}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    raise LookupError(f"sequence {name or mob_id!r} not found in {os.path.basename(bin_path)}")


def _at(tracks, frame):
    """What plays at a frame: {label: (mob, source_frame)}."""
    out = {}
    for lab, segs in tracks.items():
        for s, ln, mob, st in segs:
            if s <= frame < s + ln:
                out[lab] = (mob, st + frame - s)
                break
    return out


def _window(tracks, a, z):
    return {(lab, mob) for lab, segs in tracks.items() for s, ln, mob, st in segs if s < z and s + ln > a}


def _order(tracks, a, z):
    """Per track, the ORDER of clips in [a, z): a swap of two shots keeps the set but changes this."""
    return {lab: tuple(mob for s, ln, mob, st in sorted(segs) if s < z and s + ln > a) for lab, segs in tracks.items()}


def _find(tracks, mob, src, tol=12):
    """Record frames in `tracks` where (mob, src) plays (± tol source frames)."""
    hits = []
    for lab, segs in tracks.items():
        for s, ln, m, st in segs:
            if m == mob and st - tol <= src < st + ln + tol:
                hits.append(s + max(0, min(ln - 1, src - st)))
    return hits


MIN_SHARED = 0.3


def followup(notes, old, new, fps=25, win_s=3):
    """Per timed/untimed note: did the later version change what the note was about? Evidence only."""
    rows = []
    mo = {m for segs in old["tracks"].values() for _, _, m, _ in segs}
    mn = {m for segs in new["tracks"].values() for _, _, m, _ in segs}
    shared = len(mo & mn) / max(1, len(mo))
    if shared < MIN_SHARED:
        # consolidate / transcode / relink give every clip a new id: "changed" would mean nothing
        why = (f"only {shared:.0%} of the noted cut's clips exist in the new cut by identity "
               "(consolidated/transcoded/relinked?) — compare these two by eye")
        return [{**n, "status": "CHECK BY HAND", "why": why if n["frame"] is not None else "global note"} for n in notes]
    for n in notes:
        if n["frame"] is None:
            rows.append({**n, "status": "CHECK BY HAND", "why": "global note: no place in the cut"}); continue
        t = n["frame"]
        here = _at(old["tracks"], t)
        vid = [here[k] for k in sorted((k for k in here if k.startswith("V")), key=lambda x: -int(x[1:]))]
        anchor = vid[0] if vid else (here.get("A1") or next(iter(here.values()), None))
        if not anchor:
            rows.append({**n, "status": "CHECK BY HAND", "why": "nothing plays there in the noted cut"}); continue
        found = _find(new["tracks"], *anchor)
        w = win_s * fps
        before = _window(old["tracks"], t - w, t + w)
        if not found:
            rows.append({**n, "status": "ADDRESSED?", "why": "the shot at the note is no longer in the new cut"}); continue
        t2 = min(found, key=lambda x: abs(x - t))
        after = _window(new["tracks"], t2 - w, t2 + w)
        gone, added = before - after, after - before
        if n["kind"] == "cut":
            # a 'lose X' note: is the material that played AT the note still anywhere in the new cut?
            still = [lab for lab, (mob, src) in here.items() if _find(new["tracks"], mob, src, tol=fps)]
            if still and not gone:
                rows.append({**n, "status": "OPEN", "why": f"same material still plays around {frames_to_tc(t2, fps)}",
                             "new_frame": t2}); continue
        reordered = [lab for lab, seq in _order(old["tracks"], t - w, t + w).items()
                     if seq and seq != _order(new["tracks"], t2 - w, t2 + w).get(lab)]
        if not gone and not added and reordered:
            rows.append({**n, "status": "ADDRESSED?", "new_frame": t2,
                         "why": f"same clips, new order on {', '.join(reordered[:4])} (now at {frames_to_tc(t2, fps)})"})
            continue
        if not gone and not added:
            rows.append({**n, "status": "OPEN", "why": f"±{win_s}s around the note is unchanged (now at "
                                                         f"{frames_to_tc(t2, fps)})", "new_frame": t2})
        else:
            rows.append({**n, "status": "ADDRESSED?", "new_frame": t2,
                         "why": f"±{win_s}s around the note changed: {len(gone)} clip(s) out, {len(added)} in "
                                f"(now at {frames_to_tc(t2, fps)})"})
    return rows


# ---------------------------------------------------------------- plan / apply (live, sandbox only)
def _colors(name):
    lc = (biblemod.load(name) or {}).get("notes_in"); lc = lc if isinstance(lc, dict) else {}
    return lc.get("timed_color", "Blue"), lc.get("approx_color", "White")


def plan(project, notes_file, sequence, author="Notes", fps=25):
    root = proj.find_project(project)
    name = os.path.basename(root)
    paths.check_read(notes_file)
    notes = parse(open(notes_file, encoding="utf-8", errors="replace").read(), fps)
    hit = None
    for b in proj.list_bins(root):
        try:
            sm = sequence_map(b["path"], name=sequence)
            hit = (b, sm); break
        except LookupError:
            continue
    if not hit:
        raise LookupError(f"no sequence named {sequence!r} in {name}")
    b, sm = hit
    timed_c, approx_c = _colors(name)
    marks, warnings = [], []
    for n in notes:
        if n["frame"] is None:
            continue
        if n["frame"] >= sm["length"]:
            warnings.append(f"{n['id']} at {n['tc']} is past the end of the cut ({frames_to_tc(sm['length'], fps)})"); continue
        approx = n["scope"] == "untimed"
        marks.append({"note": n["id"], "frame": n["frame"], "record_tc": frames_to_tc(sm["tc_start"] + n["frame"], fps),
                      "color": approx_c if approx else timed_c,
                      "comment": (f"[{author} {n['id']}{' ~' + n['anchor'] if approx else ''}] " + n["text"])[:500]})
    stamp = dt.date.fromtimestamp(paths.now()).strftime("%y%m%d")
    return {"project": name, "notes_file": notes_file, "author": author, "sequence": sequence, "source_bin": b["path"],
            "sequence_mob": sm["mob_id"], "length": sm["length"], "tc_start": sm["tc_start"], "notes": notes,
            "markers": marks, "warnings": warnings,
            "copy_name": f"{sequence.split('.Copy')[0]}_NOTES_{re.sub(r'[^A-Za-z0-9]+', '', author)}_{stamp}",
            "dest_bin": f"BR NOTES {stamp}"}


def checklist_md(p, follow=None):
    L = [f"# Notes — {p['author']} on {p['sequence']}", f"Project {p['project']} · {len(p['notes'])} notes · "
         f"locators on `{p['copy_name']}` in `{p['dest_bin']}`", ""]
    fu = {r["id"]: r for r in (follow or [])}
    for n in p["notes"]:
        where = n["tc"] or (n.get("anchor") and f"~{n['anchor']}") or "global"
        st = fu.get(n["id"], {}).get("status", "OPEN")
        box = "x" if st == "ADDRESSED?" else " "
        L.append(f"- [{box}] **{n['id']}** `{where}` ({n['kind']}) {n['text']}"
                 + (f"  \n  _{st}: {fu[n['id']]['why']}_" if n["id"] in fu else ""))
    return "\n".join(L) + "\n"


def _markers(c, mob):
    g = c.stream("GetMarkers", {"mob_id": mob})
    return [x for body in g for x in (body.get("info") or body.get("markers") or [])]


def apply(p):
    """Live, sandbox only. Idempotent: an existing copy is reused and a note already placed is not placed twice.
    2026-11-05 lesson: AddMarkers answers 'Completed' and silently drops markers without `length`; so every
    marker carries length=1 and the result is counted back by its comment tag, never trusted from the reply."""
    from .mcapi import MCAPI
    from .guard import check_write, WriteRefused
    from . import writer
    import glob
    t0 = time.time()
    c = MCAPI(timeout=15.0)
    try:
        proj_path = check_write(c)
    except WriteRefused as e:
        return {"ok": False, "refused": str(e)}
    if os.path.basename(os.path.normpath(proj_path)) != p["project"]:
        return {"ok": False, "refused": f"open project is not {p['project']!r}"}
    tag = f"[{p['author']} "
    rec = {"notes": len(p["notes"]), "markers_planned": len(p["markers"])}
    src = p["source_bin"]
    with writer.job("notes_in", p["project"]) as j:
        wins = lambda: {w.get("name") for w in c.call("GetListOfWindows", {}).get("body", {}).get("windows", [])}
        opened = []
        def ensure_open(bp, ro=False):
            if os.path.splitext(os.path.basename(bp))[0] not in wins():
                c.call("OpenBin", {"bin_path": bp, "read_only": ro}); time.sleep(2.0); opened.append(bp)
        ensure_open(src)
        orig = api_id(p["sequence_mob"])
        orig_before = len(_markers(c, orig))
        hits = glob.glob(os.path.join(proj_path, "**", p["dest_bin"] + ".avb"), recursive=True)
        if not hits:
            c.call("CreateBin", {"folder_path": "", "bin_name": p["dest_bin"], "option": "FloatBin"}); time.sleep(2.0)
            hits = glob.glob(os.path.join(proj_path, "**", p["dest_bin"] + ".avb"), recursive=True)
        dest = hits[0]
        ensure_open(dest)
        have = [i for i in c.stream("GetListOfBinItems", {"bin_path": dest, "bin_flags": ["sequences"]})
                if i.get("mob_name") == p["copy_name"]]
        if have:
            new = have[0]["mob_id"]; rec["copy"] = "reused"
        else:
            j.step("duplicate")
            d = c.call("DuplicateBinItems", {"bin_path": src, "mob_id": [orig]})
            ids = d.get("body", {}).get("mob_id") or []
            if len(ids) != 1 or norm_id(ids[0]) == norm_id(orig):
                return {**rec, "ok": False, "error": f"DuplicateBinItems returned {ids!r}"}
            new = ids[0]; time.sleep(1.0)
            c.call("MoveBinItems", {"source_bin_path": src, "destination_bin_path": dest, "mob_id": [new]}); time.sleep(1.0)
            c.call("SetMobInfo", {"mob_id": new, "column": {"column_name": "Name", "column_value": p["copy_name"]}})
            rec["copy"] = "made"
        rec["copy_mob"] = new
        j.step("markers")
        placed = {m.get("comment") for m in _markers(c, new) if (m.get("comment") or "").startswith(tag)}
        todo = [m for m in p["markers"] if m["comment"] not in placed]
        if todo:
            info = [{"name": p["author"], "track_label": {"type": "TRACKTYPE_PICTURE", "number": 1}, "offset": m["frame"],
                     "length": 1, "comment": m["comment"], "color": m["color"], "user": "Binrunner"} for m in todo]
            c.call("AddMarkers", {"mob_id": new, "info": info}); time.sleep(1.0)
        mine = [m for m in _markers(c, new) if (m.get("comment") or "").startswith(tag)]
        want = {(m["frame"], m["comment"]) for m in p["markers"]}
        got = {(int(m.get("offset", -1)), m.get("comment")) for m in mine}
        rec.update(markers_added_now=len(todo), markers_on_copy=len(mine), missing=sorted(f for f, _ in want - got),
                   original_markers_before=orig_before, original_markers_after=len(_markers(c, orig)))
        j.step("flush")
        for bp in reversed(opened):
            try:
                c.call("CloseBin", {"bin_path": bp}); time.sleep(2.0)
            except Exception as e:
                rec.setdefault("flush_notes", []).append(f"{os.path.basename(bp)}: {type(e).__name__}")
        o = binread.read_bin(src, with_media=False)
        rec["original_still_in_source"] = any(norm_id(i.mob_id) == norm_id(orig) for i in o.items)
        rec["copy_left_in_source"] = any(norm_id(i.mob_id) == norm_id(new) for i in o.items)
        rec["copy_in_dest"] = [i.name for i in binread.read_bin(dest, with_media=False).items if norm_id(i.mob_id) == norm_id(new)]
        rec["dest_path"] = dest
    rec["ok"] = (not rec["missing"] and rec["markers_on_copy"] == len(p["markers"])
                 and rec["original_markers_before"] == rec["original_markers_after"]
                 and rec["original_still_in_source"] and not rec["copy_left_in_source"] and bool(rec["copy_in_dest"]))
    rec["seconds"] = round(time.time() - t0, 1)
    store.log_run(store.connect(), "notes_in", p["project"], t0, rec["ok"],
                  f"{rec['markers_on_copy']}/{len(p['markers'])} locators on {p['copy_name']}", rec)
    return rec


def write_checklist(p, follow=None):
    d = os.path.join(os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports")), p["project"])
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, f"notes_{p['copy_name']}.md")
    open(f, "w").write(checklist_md(p, follow))
    return f


def notes_in(project, notes_file, sequence, author="Notes", apply_=False, compare_to=None):
    """Plan (default) or apply; with compare_to, also check which notes a later version addressed."""
    p = plan(project, notes_file, sequence, author)
    out = {k: v for k, v in p.items() if k not in ("notes",)}
    out["notes"] = [{k: n[k] for k in ("id", "scope", "tc", "kind", "text")} for n in p["notes"]]
    follow = None
    if compare_to:
        root = proj.find_project(project)
        old = sequence_map(p["source_bin"], name=sequence)
        newm = None
        for b in proj.list_bins(root):
            try:
                newm = sequence_map(b["path"], name=compare_to); break
            except LookupError:
                continue
        if newm is None:
            out["followup_error"] = f"no sequence named {compare_to!r}"
        else:
            follow = followup(p["notes"], old, newm)
            out["followup"] = [{k: r.get(k) for k in ("id", "tc", "kind", "status", "why")} for r in follow]
    if apply_:
        out["applied"] = apply(p)
    out["checklist"] = write_checklist(p, follow)
    return out
