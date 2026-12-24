"""online_cleanup — pyavb edit of an Avid-native ONLINE copy (the editor 2026-11-12, fields mapped 2026-11-16).

Runs on a bin FILE with Avid closed (or the bin closed in Avid); never on the original sequence.
Discards (house bible online_cleanup.discard):
  muted clips   Selector segment with attributes _DISABLE_CLIP_FLAG = 1  -> Filler of the same length
  muted tracks  Track.attributes AudioMixerCompMute = 1                  -> track emptied (kept), flag cleared
  hidden video  video tracks above the one whose session_attr _MONSTATE = 1 -> emptied (kept)
  locators      every attributes['_TMP_CRM'] list                          -> emptied
Tracks named in online_cleanup.keep_tracks (REVERB, MUSIC OPTIONS) are left exactly as they are.
Lane moves: move_segments() relocates segments to the next free track of a lane, record positions unchanged.
Gate: avb_integrity.compare(before, after) must pass and every track must keep the sequence length.
"""
from __future__ import annotations
import avb
from . import avb_container, avb_integrity, seqcheck
from .mobid import norm_id

DISCARDS = ("muted clips", "muted tracks", "hidden video", "locators")
_KEEP = []   # strong refs to edited objects until the file is written (pyavb caches objects weakly)


def residue(m, keep_tracks=("REVERB", "MUSIC OPTIONS")):
    """What is still there after a clean (read back from the WRITTEN file): muted spans, locators, hidden video."""
    keep = {k.upper() for k in keep_tracks}
    kept = {label(t) for t in m.tracks if (track_name(t) or "").upper() in keep}
    mu = {k: v for k, v in muted_spans(m).items() if k not in kept}
    loc = orph = 0
    mon = [t.index for t in m.tracks if t.media_kind == "picture"
           and (t.property_data.get("session_attr") or {}).get("_MONSTATE") == 1]
    hidden = []
    for t in m.tracks:
        if t.component is None or label(t) in kept:
            continue
        if type(t.component).__name__ == "Sequence":
            orph += len(_orphans(t.component))
        for c in _walk(t.component):
            at = _attrs(c)
            crm = at.get("_TMP_CRM") if hasattr(at, "get") else None
            loc += len(crm or [])
        if t.media_kind == "picture" and len(mon) == 1 and t.index > mon[0]:
            if any(type(c).__name__ != "Filler" for c in getattr(t.component, "components", [])):
                hidden.append(label(t))
    return {"muted_spans": sum(len(v) for v in mu.values()), "locators": loc, "hidden_video": hidden,
            "orphan_transitions": orph}


def tc(fr: int, fps: int = 25) -> str:
    return "%02d:%02d:%02d:%02d" % (fr // (3600 * fps), fr // (60 * fps) % 60, fr // fps % 60, fr % fps)


def label(t) -> str:
    k = getattr(t, "media_kind", "?")
    return {"picture": "V", "sound": "A"}.get(k, k) + str(t.index)


def track_name(t):
    a = t.property_data.get("attributes")
    try:
        n = a.get("_COMMENT") if a is not None else None
    except Exception:
        n = None
    return (n or "").strip() or None


def layout(seq):
    """[(component, record position)] with Avid's transition-overlap rule; plus total length."""
    out, pos = [], 0
    for c in seq.components:
        if "Transition" in type(c).__name__:
            pos -= c.length
            out.append((c, pos))
            continue
        out.append((c, pos))
        pos += c.length
    return out, pos


def _attrs(o):
    a = o.property_data.get("attributes") if hasattr(o, "property_data") else None
    return a if a is not None else {}


def _filler(f, kind, n):
    x = f.create.Filler()
    x.media_kind = kind
    x.length = n
    return x


def _empty_track(f, t):
    comp = t.component
    kind, total = comp.media_kind, int(comp.length)
    if type(comp).__name__ == "Sequence":
        comp.components = [_filler(f, kind, total)]
    else:
        s = f.create.Sequence(); s.media_kind = kind; s.components = [_filler(f, kind, total)]
        t.component = s
    return total


def _children(o):
    """Components nested in a component (effect inputs, selector alternates, sequence items)."""
    pd = getattr(o, "property_data", {}) or {}
    if "components" in pd:
        for c in pd["components"] or []:
            yield c
    for t in pd.get("tracks") or []:
        if getattr(t, "component", None) is not None:
            yield t.component
    if pd.get("selected") is not None and isinstance(pd.get("components"), list):
        pass


def _walk(o):
    stack = [o]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(_children(x))


def _drop_muted_clips(f, seq, lab, rec, offset=0):
    """Replace muted Selector segments in a Sequence (recursing into nested sequences) with filler."""
    if type(seq).__name__ != "Sequence":
        for ch in _children(seq):
            _drop_muted_clips(f, ch, lab, rec, offset)
        return
    comps, _ = layout(seq)
    new = []
    for c, p in comps:
        if type(c).__name__ == "Selector" and _attrs(c).get("_DISABLE_CLIP_FLAG") == 1:
            new.append(_filler(f, c.media_kind, c.length))
            rec.append({"track": lab, "at": tc(offset + p), "frames": int(c.length), "nested": bool(offset)})
        else:
            new.append(c)
            if type(c).__name__ != "Filler":
                for ch in _children(c):
                    _drop_muted_clips(f, ch, lab, rec, offset + p)
    seq.components = new


def muted_spans(m):
    """label -> [(start, end)] record spans that do not play: muted clips (any depth) and whole muted tracks."""
    out = {}

    def rec(o, lab, off):
        if type(o).__name__ != "Sequence":
            for ch in _children(o):
                rec(ch, lab, off)
            return
        comps, _ = layout(o)
        for c, p in comps:
            if type(c).__name__ == "Selector" and _attrs(c).get("_DISABLE_CLIP_FLAG") == 1:
                out.setdefault(lab, []).append((off + p, off + p + int(c.length)))
            elif type(c).__name__ != "Filler" and not _is_t(c):
                for ch in _children(c):
                    rec(ch, lab, off + p)

    for t in m.tracks:
        if t.component is None:
            continue
        lab = label(t)
        if _attrs(t).get("AudioMixerCompMute") == 1:
            out[lab] = [(0, int(t.component.length))]
            continue
        rec(t.component, lab, 0)
    return out


def _orphans(seq):
    comps = list(seq.components)
    return [i for i, c in enumerate(comps) if _is_t(c) and 0 < i < len(comps) - 1
            and type(comps[i - 1]).__name__ == "Filler" and type(comps[i + 1]).__name__ == "Filler"]


def _drop_orphan_transitions(f, seq):
    """A fade left between two fillers (its clips were muted and removed) -> one filler; track length unchanged."""
    n = 0
    while True:
        idx = _orphans(seq)
        if not idx:
            return n
        i = idx[0]
        cur = list(seq.components)
        merged = _filler(f, cur[i - 1].media_kind, int(cur[i - 1].length) + int(cur[i + 1].length) - int(cur[i].length))
        seq.components = cur[:i - 1] + [merged] + cur[i + 2:]
        n += 1


def clean_mob(f, m, keep_tracks=("REVERB", "MUSIC OPTIONS"), discard=DISCARDS):
    keep = {k.upper() for k in keep_tracks}
    tracks = list(m.tracks)
    rec = {"muted_clips": [], "muted_tracks": [], "hidden_video": [], "locators": 0, "kept_as_is": []}
    mon = [t.index for t in tracks if t.media_kind == "picture"
           and (t.property_data.get("session_attr") or {}).get("_MONSTATE") == 1]
    rec["video_monitor"] = f"V{mon[0]}" if len(mon) == 1 else None
    for t in tracks:
        lab, name = label(t), track_name(t)
        if name and name.upper() in keep:
            rec["kept_as_is"].append(f"{lab} {name}")
            continue
        if t.media_kind not in ("picture", "sound") or t.component is None:
            continue
        a = _attrs(t)
        if "muted tracks" in discard and a.get("AudioMixerCompMute") == 1:
            segs = sum(1 for c in getattr(t.component, "components", []) if type(c).__name__ != "Filler")
            _empty_track(f, t); a["AudioMixerCompMute"] = 0
            rec["muted_tracks"].append({"track": lab, "name": name, "segments": segs})
            continue
        if "hidden video" in discard and t.media_kind == "picture" and len(mon) == 1 and t.index > mon[0]:
            segs = sum(1 for c in getattr(t.component, "components", []) if type(c).__name__ != "Filler")
            if segs:
                _empty_track(f, t)
                rec["hidden_video"].append({"track": lab, "segments": segs})
            continue
        if "muted clips" in discard:
            _drop_muted_clips(f, t.component, lab, rec["muted_clips"])
            if type(t.component).__name__ == "Sequence":
                rec["orphan_transitions"] = rec.get("orphan_transitions", 0) + _drop_orphan_transitions(f, t.component)
        if "locators" in discard:
            for c in _walk(t.component):
                at = _attrs(c)
                crm = at.get("_TMP_CRM") if hasattr(at, "get") else None
                if crm:
                    rec["locators"] += len(crm)
                    _KEEP.extend([crm, at, c])
                    # 11-16: clearing the TimeCrumbList in place did NOT reach the file (87 reported, 87 still written).
                    # Deleting the key does (most clips carry no _TMP_CRM at all); verified by residue() after write.
                    del at["_TMP_CRM"]
                    if hasattr(at, "mark_modified"):
                        at.mark_modified()
    return rec


def clean_bin(in_path, out_path, mob_id, **kw):
    """Edit `in_path` (never written) -> `out_path`; gate with avb_integrity + length check."""
    with avb.open(in_path) as f:
        m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
        before_len = {label(t): int(t.component.length) for t in m.tracks if t.component is not None}
        rec = clean_mob(f, m, **kw)
        f.write(out_path)
        _KEEP.clear()
    with avb.open(out_path) as f:
        m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
        after_len = {label(t): int(t.component.length) for t in m.tracks if t.component is not None}
        rec["residue"] = residue(m, kw.get("keep_tracks", ("REVERB", "MUSIC OPTIONS")))
    rec["length_ok"] = before_len == after_len and not any(rec["residue"].values())
    rec["integrity"] = {k: v for k, v in avb_integrity.compare(in_path, out_path).items() if k != "new_shared"}
    rec["container"] = avb_container.compare_shape(in_path, out_path, allow_object_changes=True)   # still Avid-shaped
    rec["ok"] = rec["length_ok"] and rec["integrity"]["ok"] and rec["container"]["ok"]
    return rec


# ---------------------------------------------------------------- lane moves (the editor 11-12: busy lane -> next free track)
LANES = ("dialogue", "music", "sfx")
LANE_PREFIX = {"dialogue": "DIALOGUE", "music": "MUSIC", "sfx": "SFX"}


def _is_t(c):
    return "Transition" in type(c).__name__


def _merge_fillers(f, seq):
    out = []
    for c in seq.components:
        if out and type(c).__name__ == "Filler" and type(out[-1]).__name__ == "Filler":
            out[-1] = _filler(f, c.media_kind, out[-1].length + c.length)
        else:
            out.append(c)
    seq.components = out


def _groups(seq, kinds_at, lane, tone=False):
    """Top-level segments on a track whose content kind differs from the track's lane.
    kinds_at(pos, len) -> set of kinds of the clips used inside that span. tone=True also yields pure tone
    segments (bleeps) as kind 'tone' unless the track is itself a bleeps track.
    Yields dicts: idx (component indices incl. transitions), start/end (record frames of the clip part),
    kind, or refused=reason."""
    comps, _ = layout(seq)
    n = len(comps)
    for i, (c, p) in enumerate(comps):
        if _is_t(c) or type(c).__name__ == "Filler":
            continue
        kinds = kinds_at(p, int(c.length))
        if tone and kinds == {"tone"} and lane != "bleeps":
            ks = {"tone"}
        else:
            ks = kinds - {"tone"}
            if not ks or ks == {lane} or lane not in LANES:
                continue
        g = {"start": p, "end": p + int(c.length), "kinds": sorted(ks)}
        if len(ks) > 1:
            yield {**g, "refused": f"mixed content {sorted(ks)}"}
            continue
        idx = [i]
        ok = True
        for side, j, k2 in (("left", i - 1, i - 2), ("right", i + 1, i + 2)):
            if 0 <= j < n and _is_t(comps[j][0]):
                other = comps[k2][0] if 0 <= k2 < n else None
                if other is not None and type(other).__name__ != "Filler":
                    ok = False
                    yield {**g, "refused": f"{side} transition joins it to another clip"}
                    break
                idx.append(j)
        if ok:
            yield {**g, "idx": sorted(idx), "kind": next(iter(ks))}


def _free_blocks(seq):
    """[(free_start, free_end, component index)] of filler usable for placement (transition overlaps excluded)."""
    comps, _ = layout(seq)
    out = []
    for i, (c, p) in enumerate(comps):
        if type(c).__name__ != "Filler":
            continue
        s, e = p, p + int(c.length)
        if i > 0 and _is_t(comps[i - 1][0]):
            s = comps[i - 1][1] + int(comps[i - 1][0].length)
        if i + 1 < len(comps) and _is_t(comps[i + 1][0]):
            e = comps[i + 1][1]
        out.append((s, e, i))
    return out


def _place(f, seq, items, start, end):
    """Put items (in order, transitions included) so their clip part covers [start, end). Returns True on success."""
    _merge_fillers(f, seq)
    comps, _ = layout(seq)
    for s, e, i in _free_blocks(seq):
        if s <= start and end <= e:
            fc, fp = comps[i]
            lead = int(items[0].length) if _is_t(items[0]) else 0
            net = sum(-int(x.length) if _is_t(x) else int(x.length) for x in items)
            a = start + lead - fp
            b = fp + int(fc.length) - (fp + a + net)
            new = ([_filler(f, fc.media_kind, a)] if a else []) + list(items) + ([_filler(f, fc.media_kind, b)] if b else [])
            cur = list(seq.components)
            seq.components = cur[:i] + new + cur[i + 1:]
            return True
    return False


def _lift(f, seq, idx):
    """Remove components idx from seq, leaving filler of the same net length. Returns the removed items."""
    cur = list(seq.components)          # iterating derefs; indexing the raw list gives AVBObjectRef
    items = [cur[i] for i in idx]
    net = sum(-int(x.length) if _is_t(x) else int(x.length) for x in items)
    kind = next(x.media_kind for x in items if not _is_t(x))
    seq.components = cur[:idx[0]] + [_filler(f, kind, net)] + cur[idx[-1] + 1:]
    _merge_fillers(f, seq)
    return items


def sound_trackrefs(m):
    """TrackRefs under top-level sound tracks (relative track references could break when tracks are renumbered)."""
    out = []

    def rec(o, lab):
        pd = getattr(o, "property_data", {}) or {}
        if type(o).__name__ == "TrackRef":
            out.append((lab, pd.get("relative_scope"), pd.get("relative_track")))
        for c in (pd.get("components") or []):
            rec(c, lab)
        for t in (pd.get("tracks") or []):
            for k in ("component", "filler_proxy"):
                c = t.property_data.get(k)
                if c is not None:
                    rec(c, lab)

    for t in m.tracks:
        if t.media_kind == "sound":
            for k in ("component", "filler_proxy"):
                c = t.property_data.get(k)
                if c is not None:
                    rec(c, label(t))
    return out


def _new_track(f, m, template, name, after_index=None):
    """Fresh audio track copying the template's settings, INSERTED right after sound track `after_index` (the editor 11-16:
    a new lane track sits with its lane; every later audio track is bumped down by one). Default: after the last one.
    Every Attributes object is a NEW copy (11-13 crash rule); render caches (bob_data, filler_proxy) are not copied."""
    tracks = list(m.tracks)
    snd = [t for t in tracks if t.media_kind == "sound"]
    if after_index is None:
        after_index = max(t.index for t in snd)
    pos = max(i for i, t in enumerate(tracks) if t.media_kind == "sound" and t.index <= after_index)
    nt = f.create.Track()
    for k, v in template.property_data.items():
        if k in ("component", "index", "attributes", "bob_data", "filler_proxy"):
            continue
        if type(v).__name__ == "Attributes":
            fresh = f.create.Attributes()
            for kk, vv in v.items():
                fresh[kk] = vv
            nt.property_data[k] = fresh
        elif hasattr(v, "property_data"):
            raise RuntimeError(f"track property {k} is an object ({type(v).__name__}); copy it explicitly")
        else:
            nt.property_data[k] = v
    for t in snd:
        if t.index > after_index:
            t.index = t.index + 1
    nt.index = after_index + 1
    attrs = f.create.Attributes()
    for k, v in (template.property_data.get("attributes") or {}).items():
        attrs[k] = v
    attrs["_COMMENT"] = name
    if "AudioMixerCompMute" in attrs:
        attrs["AudioMixerCompMute"] = 0
    nt.attributes = attrs
    total = int(template.component.length)
    sq = f.create.Sequence(); sq.media_kind = "sound"; sq.components = [_filler(f, "sound", total)]
    nt.component = sq
    tracks.insert(pos + 1, nt)
    m.tracks = tracks
    return nt


def move_lanes(f, m, analysis, keep_tracks=("REVERB", "MUSIC OPTIONS"), bleeps=None):
    """Move wrong-lane segments to the next free track of their lane; a new track only when every one is busy, inserted
    right after the lane's last track (later tracks bumped down). bleeps={'name': 'BLEEPS', 'after': 'REVERB'} also
    moves every tone clip to the bleeps track (created right after the `after` track when missing)."""
    import re as _re
    from .turnover import lane_of
    keep = {k.upper() for k in keep_tracks}
    uses, kind_of = analysis["walk"]["uses"], analysis["kind_of"]
    house = analysis.get("house") or {}
    bname = ((bleeps or {}).get("name") or "").upper()
    # [track, ORIGINAL label, lane, kept]: strong refs; labels change when a track is inserted, the analysis keeps the old ones
    snap = []
    for t in m.tracks:
        if t.media_kind != "sound" or t.component is None:
            continue
        lab, nm = label(t), (track_name(t) or "")
        ln = "bleeps" if bname and nm.upper().startswith(bname) else (lane_of(nm) or (house.get(lab) or {}).get("use", ""))
        snap.append([t, lab, ln, nm.upper() in keep])
    _KEEP.extend(x[0] for x in snap)
    moved, refused, new = [], [], []

    def dests(K, exclude):
        return sorted((x for x in snap if x[2] == K and not x[3] and x[0] is not exclude), key=lambda x: x[0].index)

    for t, lab, L, kept in list(snap):
        if kept or type(t.component).__name__ != "Sequence":
            continue
        if L not in LANES and not bname:
            continue
        mine = [u for u in uses if u["track"] == lab]

        def kinds_at(p, n, mine=mine):
            return {kind_of.get(u["mob"], "dialogue") for u in mine if u["rec"] < p + n and u["rec"] + u["len"] > p}

        for g in reversed(list(_groups(t.component, kinds_at, L, tone=bool(bname)))):   # right to left
            at = tc(g["start"])
            if "refused" in g:
                refused.append({"t": t, "at": at, "why": g["refused"]})
                continue
            K = "bleeps" if g["kind"] == "tone" else g["kind"]
            if K not in LANES + ("bleeps",):
                refused.append({"t": t, "at": at, "why": f"no lane for {K}"})
                continue
            items = _lift(f, t.component, g["idx"])
            ds = dests(K, t)
            placed = None
            for d in ds:
                if type(d[0].component).__name__ == "Sequence" and _place(f, d[0].component, items, g["start"], g["end"]):
                    placed = d[0]
                    break
            if placed is None:
                if K == "bleeps":
                    name = bleeps["name"] if not ds else f"{bleeps['name']} {len(ds) + 1}"
                    anchor = ds[-1][0] if ds else next(
                        (x[0] for x in snap if (track_name(x[0]) or "").upper() == (bleeps.get("after") or "").upper()), None)
                else:
                    nums = [int(x) for d in ds for x in _re.findall(r"(\d+)\s*$", track_name(d[0]) or "")]
                    name = f"{LANE_PREFIX[K]} {max(nums or [len(ds)]) + 1}"
                    anchor = ds[-1][0] if ds else t
                placed = _new_track(f, m, ds[-1][0] if ds else t, name, after_index=anchor.index if anchor is not None else None)
                _KEEP.append(placed)
                snap.append([placed, None, K, False])
                new.append(placed)
                assert _place(f, placed.component, items, g["start"], g["end"])
            moved.append({"t": t, "was": lab, "to_t": placed, "at": at, "frames": g["end"] - g["start"], "kind": g["kind"]})
    rec = {"moved": sorted(({"from": f"{x['was']} {track_name(x['t']) or ''}".strip(), "to": f"{label(x['to_t'])} {track_name(x['to_t']) or ''}".strip(),
                             "at": x["at"], "frames": x["frames"], "kind": x["kind"]} for x in moved), key=lambda r: r["at"]),
           "refused": [{"track": label(x["t"]), "at": x["at"], "why": x["why"]} for x in refused],
           "new_tracks": [{"track": label(t), "name": track_name(t)} for t in new],
           "renumbered": {f"{lab} {track_name(t) or ''}".strip(): label(t) for t, lab, _l, _k in snap if lab and lab != label(t)}}
    return rec


def _empty(t):
    c = t.component
    return type(c).__name__ == "Filler" or (type(c).__name__ == "Sequence"
                                            and all(type(x).__name__ == "Filler" for x in c.components))


def shape_tracks(f, m, ensure=(), drop_unnamed_empty=False):
    """the editor 11-16. ensure=[{'name': 'MUSIC OPTIONS 2', 'after': 'MUSIC OPTIONS'}]: add the named empty track right
    after the `after` track when it is missing. drop_unnamed_empty: remove audio tracks that have NO name and NO
    clips (named empty tracks stay; an unnamed track with clips stays and is reported)."""
    rec = {"added": [], "dropped": [], "unnamed_with_clips": []}
    for e in ensure or ():
        snd = [t for t in m.tracks if t.media_kind == "sound"]
        _KEEP.extend(snd)
        names = {(track_name(t) or "").upper(): t for t in snd}
        if e["name"].upper() in names:
            continue
        after = names.get((e.get("after") or "").upper())
        if after is None:
            rec.setdefault("skipped", []).append(f"{e['name']}: no track named {e.get('after')!r}")
            continue
        nt = _new_track(f, m, after, e["name"], after_index=after.index)
        _KEEP.append(nt)
        rec["added"].append(f"{label(nt)} {e['name']}")
    if drop_unnamed_empty:
        tracks = list(m.tracks)
        _KEEP.extend(tracks)
        gone = []
        for t in tracks:
            if t.media_kind != "sound" or track_name(t):
                continue
            if t.component is not None and not _empty(t):
                rec["unnamed_with_clips"].append(label(t))
                continue
            gone.append(t)
        if gone:
            for t in gone:
                rec["dropped"].append(label(t))
            keep = [t for t in tracks if not any(t is g for g in gone)]
            n = 0
            for t in sorted((t for t in keep if t.media_kind == "sound"), key=lambda t: t.index):
                n += 1
                if t.index != n:
                    t.index = n
            m.tracks = keep
    return rec


# ---------------------------------------------------------------- the tool: online_cleanup(stage=...)
import datetime as _dt, glob as _glob, hashlib as _hl, os as _os, shutil as _sh, subprocess as _sp, tempfile as _tempfile, time as _time

RED = "#c83939"
SCRATCH = _os.path.expanduser("~/.binrunner/scratch/online")


def _avid_running():
    return _sp.run(["pgrep", "-f", "MacOS/AvidMediaComposer"], capture_output=True).returncode == 0


def _sha(p):
    return _hl.sha256(open(p, "rb").read()).hexdigest()


def _online_bins(root):
    hits = _glob.glob(_os.path.join(_glob.escape(root), "**", "BR ONLINE *.avb"), recursive=True)
    return [b for b in hits if _os.path.relpath(b, root).split(_os.sep)[0] != "Trash"]


def _find_online(root, sequence_name):
    """(bin path, mob id) of a sequence by exact name in the BR ONLINE bins (bin files)."""
    hits = []
    for b in _online_bins(root):
        with avb.open(b) as f:
            for i in f.content.items:
                mob = i.mob
                if getattr(mob, "mob_type", "") == "CompositionMob" and getattr(mob, "name", "") == sequence_name:
                    hits.append((b, str(mob.mob_id)))
    return hits


def _others(path, mob_id):
    """Every other item of a bin file, with what it refers to."""
    from . import binread
    s = binread.read_bin(path, with_media=False, with_refs=True)
    if s.error:
        raise RuntimeError(f"cannot read {_os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): (i.name, i.kind, sorted(i.refs)) for i in s.items if norm_id(i.mob_id) != norm_id(mob_id)}


def latest_online(root, seq_name):
    """Newest '<seq_name>_ONLINE_<YYMMDD>' sequence in the BR ONLINE bins, or None."""
    import re as _re
    best = None
    for b in _online_bins(root):
        with avb.open(b) as f:
            for i in f.content.items:
                n = getattr(i.mob, "name", "") or ""
                mm = _re.fullmatch(_re.escape(seq_name) + r"_ONLINE_(\d{6})", n)
                if mm and (best is None or mm.group(1) > best[0]):
                    best = (mm.group(1), n)
    return best[1] if best else None


def _online_name(seq_name, day):
    return f"{seq_name}_ONLINE_{day}"


def online_cleanup(project, sequence=None, stage="plan", apply=False, day=None, online=None, reference=None):
    """Stages (the editor 11-12; built 11-16):
      duplicate  Avid OPEN on the duplicate project: Avid-native copy of the cut (default = live cut in CURRENT CUT) ->
                 bin 'BR ONLINE <day>', named <seq>_ONLINE_<day>, red. Original untouched.
      edit       Avid CLOSED: pyavb edit of that copy: lane moves (turnover_sound's wrong-lane clips -> next free
                 track in the lane, a new track only when all are busy) + discards (muted clips/tracks, hidden video,
                 locators). Gates: no new shared-owner object, every track keeps its length, re-check shows no
                 wrong-lane clip left except refused ones. apply=false writes a scratch copy only.
      verify     Avid OPEN: OpenBin/CloseBin twice + track read-back (the 11-13 crash showed on CloseBin).
      nulltest   Avid OPEN: export the ONLINE copy (BR Preview) and null its audio against `reference` (a .mov of
                 the original cut) — identical unless audible material was removed (then the seconds are listed).
      plan       read-only: what edit would do, run on a scratch copy of the bin."""
    from . import project as proj, writer
    from .guard import may_write, why_not, check_write, WriteRefused
    from .output import find_sequence, output
    from .turnover import sound_analysis, check_tracks
    from .nulltest import null_test
    from .mcapi import MCAPI
    from .mobid import api_id
    root = proj.find_project(project)
    name = _os.path.basename(root)
    day = day or _dt.date.today().strftime("%y%m%d")
    if not may_write(root) and stage != "plan":
        return {"ok": False, "refused": why_not(root)}

    if stage == "duplicate":
        from .livebins import LiveBinError, Session, own_bin
        src, item, _ = find_sequence(project, sequence)
        new_name = _online_name(item.name, day)
        if _find_online(root, new_name):
            return {"ok": False, "refused": f"{new_name} already exists; use stage=edit with online={new_name!r}"}
        made = None
        try:
            with writer.job("online_cleanup.duplicate", name) as j:
                c = MCAPI(timeout=60.0)
                check_write(c, root)
                dest, _ = own_bin(c, root, f"BR ONLINE {day}")
                with Session(c, root, "online_cleanup", [src, dest]) as s:
                    s.open(src)
                    s.open(dest)
                    j.step("duplicate")
                    r = s.change("DuplicateBinItems", {"bin_path": src, "mob_id": [api_id(item.mob_id)]}, new_name)
                    ids = (r.get("body") or {}).get("mob_id") or []
                    if len(ids) != 1 or norm_id(ids[0]) == norm_id(item.mob_id):
                        raise LiveBinError(f"DuplicateBinItems returned {ids!r}")
                    made = ids[0]
                    s.record("copy made", made)
                    s.change("MoveBinItems", {"source_bin_path": src, "destination_bin_path": dest, "mob_id": ids}, made)
                    s.change("SetMobInfo", {"mob_id": made, "column": {"column_name": "Name", "column_value": new_name}}, made)
                    s.change("SetMobInfo", {"mob_id": made, "column": {"column_name": "Color", "column_value": RED}}, made)
                    s.save(dest)
                    s.save(src)
        except (WriteRefused, LiveBinError, writer.WriterBusy) as e:
            return {"ok": False, "refused": str(e), **({"copy_left_in_project": made} if made else {})}
        found = _find_online(root, new_name)
        ok = len(found) == 1 and _os.path.samefile(found[0][0], dest)
        return {"ok": ok, "stage": "duplicate", "source": item.name, "online": new_name, "bin": _os.path.relpath(dest, root),
                "mob_id": found[0][1] if found else None,
                "next": "quit Avid (it saves the bins), then online_cleanup(stage='edit', apply=True, online=...)"}

    online = online or (_online_name(find_sequence(project, sequence)[1].name, day) if stage != "plan" or sequence is None else None)
    hits = _find_online(root, online) if online else []
    if stage == "plan" and not hits:
        src, item, _ = find_sequence(project, sequence)
        hits, online = [(src, item.mob_id)], item.name
    if len(hits) != 1:
        return {"ok": False, "refused": f"{len(hits)} sequences named {online!r} in BR ONLINE bins"}
    bin_path, mob_id = hits[0]

    if stage in ("edit", "plan"):
        if stage == "edit" and apply and _avid_running():
            return {"ok": False, "refused": "Avid is running: quit it (it saves the bins), then run edit again"}
        _os.makedirs(SCRATCH, exist_ok=True)
        from . import confirm
        from .livebins import back_up, backup_dir
        work = _tempfile.mkdtemp(prefix=_dt.datetime.now().strftime("%y%m%d-%H%M%S-"), dir=SCRATCH)   # one per run
        snap = _os.path.join(work, "in.avb"); out = _os.path.join(work, "out.avb")
        _sh.copy2(bin_path, snap); before = _sha(snap)
        an = sound_analysis(name, snap, mob_id)
        b = __import__("avidmcp.bible", fromlist=["load"]).load(name) or {}
        keep = tuple(((b.get("online_cleanup") or {}).get("keep_tracks")) or ("REVERB", "MUSIC OPTIONS"))
        with (writer.job("online_cleanup.edit", name) if stage == "edit" else _nullctx()):
            with avb.open(snap) as f:
                m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
                lens0 = {label(t): int(t.component.length) for t in m.tracks if t.component is not None}
                moves = move_lanes(f, m, an, keep_tracks=keep, bleeps=(b.get("online_cleanup") or {}).get("bleeps_track"))
                disc = clean_mob(f, m, keep_tracks=keep)
                oc = b.get("online_cleanup") or {}
                shape = shape_tracks(f, m, ensure=oc.get("ensure_tracks") or (),
                                     drop_unnamed_empty=bool(oc.get("drop_unnamed_empty_tracks")))
                f.write(out)
                _KEEP.clear()
            with avb.open(out) as f:
                m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
                lens1 = {label(t): int(t.component.length) for t in m.tracks if t.component is not None}
                left_over = residue(m, keep)
            total = set(lens0.values())
            length_ok = len(total) == 1 and set(lens1.values()) == total      # tracks may be added/dropped/renumbered
            integ = avb_integrity.compare(snap, out)
            an2 = sound_analysis(name, out, mob_id)
            _rows, finds = check_tracks(an2["tinfo"], an2["walk"]["uses"], an2["kind_of"], an2["house"], 25)
            left = [f_ for f_ in finds if f_["rule"] == "wrong_lane"]
            refused_tracks = {r["track"] for r in moves["refused"]}
            lanes_ok = all(f_["track"] in refused_tracks for f_ in left)
            clean_ok = not any(left_over.values())
            cont = avb_container.compare_shape(snap, out, allow_object_changes=True)   # still Avid-shaped (11-17 decompile)
            rules = seqcheck.check_file(out)             # Avid's own sequence rules + one holder per object
            others = _others(snap, mob_id) == _others(out, mob_id)       # the rest of the bin came through
            ok = length_ok and integ["ok"] and lanes_ok and clean_ok and cont["ok"] and rules["ok"] and others
            res = {"stage": stage, "online": online, "bin": _os.path.relpath(bin_path, root), "lane_moves": moves,
                   "discards": {k: v for k, v in disc.items() if k not in ("length_ok", "integrity", "ok")},
                   "track_shape": shape,
                   "gates": {"lengths": length_ok, "rest_of_bin": others, "integrity": integ["ok"], "container": cont["ok"],
                             "container_differences": cont["differences"],
                             "avid_rules": rules["by_rule"] or "pass", "avid_rule_findings": rules["findings"][:10],
                             "wrong_lane_left": [(x["track"], x["at"]) for x in left],
                             "left_in_written_file": left_over},
                   "scratch": out, "ok": ok}
            if stage == "plan" or not apply:
                return {**res, "mode": "plan only: scratch copy written, project untouched"}
            if not ok:
                return {**res, "applied": False}
            if _avid_running():
                return {**res, "ok": False, "applied": False, "refused": "Avid started during the edit"}
            if _sha(bin_path) != before:
                return {**res, "ok": False, "applied": False, "refused": "the bin changed during the edit; run again"}
            why = avb_container.refuse_target(root, bin_path)     # Trash / Attic / bin-UID twin (11-17 RE)
            if why:
                return {**res, "ok": False, "applied": False, "refused": why}
            changed = confirm.changed_since_yes("online_cleanup", project, res)
            if changed:
                return {**res, "ok": False, "applied": False, "refused": changed}
            bdir = backup_dir("online_cleanup")
            back_up(bdir, root, [bin_path])
            bak = _os.path.join(bdir, _os.path.relpath(bin_path, root))
            # Avid keeps the bin's view state (BINSTATE_RSRC) and its ATob/ATve type in xattrs; pyavb writes
            # neither: put_file carries the original's over and swaps the finished file in, in one step.
            avb_container.copy_sidecar(bin_path, out)
            if _avid_running() or _sha(bin_path) != before:
                return {**res, "ok": False, "applied": False, "refused": "Avid was started, or the bin changed, just now; nothing was written"}
            avb_container.put_file(out, bin_path, sidecar_from=bin_path, overwrite=True)
            done = _sha(bin_path) == _sha(out)
            return {**res, "ok": done, "applied": done, "backup": bdir,
                    "sidecar": avb_container.sidecar(bin_path),
                    "undo": f"with Avid closed copy {bak} back over the bin",
                    "next": "open Avid on the duplicate project, then stage='verify'"}

    c = MCAPI(timeout=60.0)
    try:
        check_write(c, root)
    except WriteRefused as e:
        return {"ok": False, "refused": str(e)}
    if stage == "verify":
        mid = api_id(mob_id); res = []
        for i in range(2):
            c.call("OpenBin", {"bin_path": bin_path, "read_only": True}); _time.sleep(3)
            if i == 0:
                tl = c.call("GetMobTrackInfo", {"mob_id": mid})["body"]["track_info_list"]["track_info"]
                res = [(t["label"].get("type", "TRACKTYPE_PICTURE").replace("TRACKTYPE_", "")[:1] + str(t["label"]["number"]),
                        t.get("custom_name", "").strip(), t.get("num_segments")) for t in tl]
            c.call("CloseBin", {"bin_path": bin_path}); _time.sleep(4)
            try:
                alive = c.call("GetAppInfo")["header"]["status"] == "Completed"
            except Exception:
                alive = False
            if not alive:
                return {"ok": False, "stage": "verify", "error": f"Avid stopped answering after CloseBin #{i + 1}"}
        return {"ok": True, "stage": "verify", "online": online, "tracks": [r for r in res if r[0].startswith("S")]}
    if stage == "nulltest":
        if not reference or not _os.path.exists(reference):
            return {"ok": False, "refused": "pass reference= a .mov export of the original cut (same preset)"}
        e = output(project, online, profile="preview", apply_=True, allow_missing=True, burn_in=False)
        if not e.get("ok"):
            return {"ok": False, "stage": "nulltest", "export": {k: e.get(k) for k in ("refused", "error", "summary")}}
        n = null_test(reference, e["export_file"])
        return {"ok": n["ok"], "stage": "nulltest", "online_export": e["export_file"], "null": n}
    return {"ok": False, "refused": f"unknown stage {stage!r}"}


class _nullctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
