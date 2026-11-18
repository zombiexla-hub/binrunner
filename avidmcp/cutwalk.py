"""Walk a cut: every segment on every track -> the master clip it plays -> that clip's media chain.

Shared by Phase 3 tools (conform_check, cue_sheet). Read-only: the bin is copied and the copy parsed.
A segment record: track label, record start/length (frames from the cut's start), the source mob, the
source in-point. A source record: clip name, mob type, media refs (managed MXF / linked file / original
source file) exactly as binread resolves them.
"""
import os, shutil, tempfile, unicodedata
from dataclasses import asdict

import avb

from . import binread, paths
from .mobid import norm_id
from .notesin import sequence_map


def nfc(s):
    return unicodedata.normalize("NFC", s or "")


def walk(bin_path, mob_id):
    sm = sequence_map(bin_path, mob_id=mob_id)
    paths.check_read(bin_path)
    tmp = tempfile.mkdtemp(prefix="binrunner-")
    c = os.path.join(tmp, "w.avb")
    shutil.copy2(bin_path, c)
    uses, sources = [], {}
    try:
        with avb.open(c) as f:
            raw = {str(i.mob.mob_id): i.mob for i in f.content.items}
            mobs = {norm_id(k): v for k, v in raw.items()}
            # muted clips / muted tracks never play: tag their uses (cue_sheet skips them; the editor 11-16 Janice STFU)
            from .online import muted_spans, label as _lab
            seq = mobs.get(norm_id(mob_id))
            spans = muted_spans(seq) if seq is not None else {}
            spans = {("A" if k.startswith("A") else k[:1]) + k[1:]: v for k, v in spans.items()}
            for label, segs in sm["tracks"].items():
                for pos, ln, mid, st in segs:
                    mu = any(a <= pos and pos + ln <= b for a, b in spans.get(label, []))
                    uses.append({"track": label, "rec": int(pos), "len": int(ln), "mob": mid, "src_in": int(st), "muted": mu})
                    if mid in sources:
                        continue
                    m = mobs.get(mid)
                    if m is None:
                        sources[mid] = {"name": "", "mob_type": "", "media": [], "missing_mob": True}
                        continue
                    media = [asdict(x) for x in binread._media_for(m, raw)] if m.mob_type != "SourceMob" else []
                    sources[mid] = {"name": m.name or "", "mob_type": m.mob_type, "media": media}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"name": sm["name"], "mob_id": sm["mob_id"], "length": sm["length"], "tc_start": sm["tc_start"],
            "tc_drop": sm.get("tc_drop"), "uses": uses, "sources": sources}


def source_files(src):
    """Original file paths behind a clip (consolidated/transcoded clips keep them as MacFileLocators)."""
    out = []
    for m in src.get("media") or []:
        p = nfc(m.get("path"))
        if m.get("kind") in ("source_file", "linked") and p and p not in out:
            out.append(p)
    return out


def per_source(walked, nominal, tc_start=0):
    """mob -> {tracks, uses, frames, first_rec}; record positions are frames from the cut's start."""
    agg = {}
    for u in walked["uses"]:
        a = agg.setdefault(u["mob"], {"tracks": [], "uses": 0, "frames": 0, "first_rec": u["rec"]})
        if u["track"] not in a["tracks"]:
            a["tracks"].append(u["track"])
        a["uses"] += 1
        a["frames"] += u["len"]
        a["first_rec"] = min(a["first_rec"], u["rec"])
    return agg


def _mob_path(m):
    """A source mob's own file (linked physical media first, then the import's MacFileLocator)."""
    d = getattr(m, "descriptor", None)
    if d is None:
        return ""
    pm = d.property_data.get("physical_media")
    for l in (binread._locators(pm) if pm is not None else []):
        p = binread.locator_path(l.property_data)
        if p and not p.endswith("/"):
            return nfc(p)
    for l in binread._locators(d):
        if type(l).__name__ == "MacFileLocator":
            p = binread.locator_path(l.property_data)
            if p:
                return nfc(p)
    return ""


def _rate(m):
    try:
        return float(m.edit_rate or 25)
    except (TypeError, ValueError):
        return 25.0


def origin(mobs, mid, frame, kind="sound", depth=0):
    """Follow one frame of a clip down its source chain to the deepest mob that names a file.
    -> (file path, seconds into that file) or None. Offsets add up level by level (SourceClip start_time,
    in the containing mob's edit units), converted to seconds at the file's level."""
    from .notesin import _segments
    m = mobs.get(mid)
    if m is None or depth > 8:
        return None
    here = (_mob_path(m), frame / _rate(m)) if m.mob_type == "SourceMob" and _mob_path(m) else None
    for tr in m.tracks:
        if str(getattr(tr, "media_kind", "")) != kind:
            continue
        for pos, ln, sub, st in _segments(tr.component):
            if pos <= frame < pos + max(ln, 1) or (ln == 0 and frame >= pos):
                deeper = origin(mobs, sub, st + (frame - pos), kind, depth + 1)
                if deeper:
                    return deeper
                return here
        break
    return here


def mob_index(bin_path):
    """norm mob id -> mob, from a private copy. Caller must not keep the objects past the returned close()."""
    paths.check_read(bin_path)
    tmp = tempfile.mkdtemp(prefix="binrunner-")
    c = os.path.join(tmp, "o.avb")
    shutil.copy2(bin_path, c)
    f = avb.open(c)
    mobs = {norm_id(str(i.mob.mob_id)): i.mob for i in f.content.items}

    def close():
        f.close()
        shutil.rmtree(tmp, ignore_errors=True)
    return mobs, close


TRACK_FORMAT = {1: "mono", 2: "stereo", 3: "5.1", 4: "7.1"}   # Avid _TRACK_FORMAT (2 = stereo seen on the pilot show)


def track_info(bin_path, mob_id):
    """label -> {name, format, mute, solo} for a sequence's tracks (V1.., A1..), from a private bin copy.
    Avid keeps the track name in the track's _COMMENT attribute and the mixer mute/solo beside it."""
    paths.check_read(bin_path)
    tmp = tempfile.mkdtemp(prefix="binrunner-")
    c = os.path.join(tmp, "t.avb")
    shutil.copy2(bin_path, c)
    out = {}
    try:
        with avb.open(c) as f:
            for bi in f.content.items:
                m = bi.mob
                if norm_id(str(m.mob_id)) != norm_id(mob_id):
                    continue
                nv = na = 0
                for tr in m.tracks:
                    kind = str(getattr(tr, "media_kind", "") or "")
                    if kind == "picture":
                        nv += 1; label = f"V{nv}"
                    elif kind == "sound":
                        na += 1; label = f"A{na}"
                    else:
                        continue
                    a = getattr(tr, "attributes", None) or {}
                    g = (lambda k: a[k] if k in a else None) if hasattr(a, "keys") else (lambda k: None)
                    out[label] = {"name": str(g("_COMMENT") or "").strip(), "format": TRACK_FORMAT.get(g("_TRACK_FORMAT"), ""),
                                  "mute": bool(g("AudioMixerCompMute")), "solo": bool(g("AudioMixerCompSolo"))}
                break
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out
