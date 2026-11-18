"""L2 bin reader: what is in a bin, read straight from the .avb with pyavb.

Read-only by construction: the bin is COPIED to a private temp dir and the copy
is parsed, so the original is never opened, locked or touched (Avid may have
it open). Nothing here can write a bin.
"""
import datetime as dt, hashlib, os, shutil, tempfile
from dataclasses import dataclass, field, asdict

import avb

from .paths import check_read, exists as path_exists, on_network

# CompositionMob usage codes seen in the editor's projects (MC 2026.8).
USAGE = {3: "effect", 4: "group", 6: "motion_effect"}


@dataclass
class MediaRef:
    kind: str            # linked | managed | source_file
    path: str = ""       # linked file or original source file
    media_mob_id: str = ""
    volume: str = ""
    exists: bool | None = None   # None = not checked (managed media needs the MXF index)


@dataclass
class Item:
    name: str
    kind: str            # sequence | clip | group | effect | motion_effect | composition
    mob_id: str
    created: str = ""
    modified: str = ""
    length: int = 0
    edit_rate: str = ""
    video_tracks: int = 0
    audio_tracks: int = 0
    color: str = ""
    mark_in: int | None = None    # Avid Mark IN/OUT (bin attributes _IN/_OUT), frames
    mark_out: int | None = None
    media: list = field(default_factory=list)
    refs: list = field(default_factory=list)   # mob ids this item points at (with_refs only)

    def to_dict(self):
        d = asdict(self)
        if not d["refs"]:
            d.pop("refs")
        return d


@dataclass
class BinSnapshot:
    path: str
    name: str
    sha256: str
    read_at: str
    items: list
    hidden_mobs: int = 0
    error: str = ""
    all_mob_ids: list = field(default_factory=list)   # every mob in the file (with_refs only)

    def to_dict(self, with_items=True):
        d = {k: v for k, v in asdict(self).items() if k not in ("items", "all_mob_ids")}
        d["item_count"] = len(self.items)
        if with_items:
            d["items"] = [i.to_dict() for i in self.items]
        return d


def _ts(v):
    try:
        return v.isoformat(timespec="seconds") if isinstance(v, dt.datetime) else str(v or "")
    except Exception:
        return ""


def _color(m):
    a = m.attributes or {}
    try:
        if "_COLOR_R" in a:
            return "#%02x%02x%02x" % (a["_COLOR_R"] >> 8, a["_COLOR_G"] >> 8, a["_COLOR_B"] >> 8)
    except Exception:
        pass
    return ""


def _kind(m):
    if m.mob_type == "MasterMob":
        return "clip"
    if m.mob_type == "CompositionMob":
        if m.usage_code in USAGE:
            return USAGE[m.usage_code]
        comps = {type(t.component).__name__ for t in m.tracks}
        return "sequence" if "Timecode" in comps or "Sequence" in comps else "composition"
    return m.mob_type


def _source_clips(component, depth=0):
    """Yield every SourceClip under a track component: sequences, effects and
    selectors (group clips) keep their inputs in `components` or in nested
    `tracks` (each a Track with a `component`)."""
    if component is None or depth > 24:
        return
    name = type(component).__name__
    if name == "SourceClip":
        yield component
        return
    pd = getattr(component, "property_data", {}) or {}
    if name == "Track":
        yield from _source_clips(pd.get("component"), depth + 1)
        return
    for key in ("components", "tracks", "input_segments", "alternates"):
        for c in pd.get(key) or []:
            yield from _source_clips(c, depth + 1)
    for key in ("component", "input_segment", "selected"):
        c = pd.get(key)
        if c is not None:
            yield from _source_clips(c, depth + 1)


def _locators(desc):
    loc = desc.property_data.get("locator") if desc is not None else None
    if loc is None:
        return []
    return loc if isinstance(loc, list) else [loc]


def _media_for(mob, mobs, depth=0, seen=None):
    """Follow SourceClips down to file/tape source mobs and describe the media."""
    seen = seen if seen is not None else set()
    out = []
    for t in mob.tracks:
        for sc in _source_clips(t.component):
            mid = str(sc.property_data.get("mob_id") or "")
            if not mid or mid in seen or mid.endswith("00000000.00000000.00000000"):
                continue
            seen.add(mid)
            src = mobs.get(mid)
            if src is None:
                continue
            if src.mob_type != "SourceMob":
                if depth < 4:
                    out += _media_for(src, mobs, depth + 1, seen)
                continue
            d = src.descriptor
            pm = d.property_data.get("physical_media") if d is not None else None
            done = False
            for l in _locators(pm) if pm is not None else []:
                p = locator_path(l.property_data)
                if p and not p.endswith("/"):  # folder-only locators sit beside the real file path
                    out.append(MediaRef("linked", path=p, media_mob_id=mid,
                                        exists=path_exists(p) if not on_network(p) else None))
                    done = True
            for l in _locators(d):
                ln = type(l).__name__
                if ln == "MSMLocator" and not done:
                    out.append(MediaRef("managed", media_mob_id=mid,
                                        volume=str(l.property_data.get("last_known_volume_utf8") or "")))
                    done = True
                elif ln == "MacFileLocator":
                    p = locator_path(l.property_data)
                    if p:
                        out.append(MediaRef("source_file", path=p, media_mob_id=mid))
                        done = True
            if depth < 4:
                out += _media_for(src, mobs, depth + 1, seen)
    return out



def locator_path(pd):
    """The full file path of a locator. Avid's path_posix is cut at the first non-ASCII character
    (macOS screenshot names carry U+202F before AM/PM: '... 12.39.14' vs '... 12.39.14\u202fPM.png');
    path_utf8 holds the whole name. Prefer path_utf8 when it extends path_posix (2026-11-07)."""
    px = pd.get("path_posix") or ""
    u8 = pd.get("path_utf8") or ""
    if u8 and (not px or (u8.startswith(px) and len(u8) > len(px))):
        return u8
    return px or u8

def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _track_counts(m):
    v = a = 0
    for t in m.tracks:
        kind = str(getattr(t, "media_kind", "") or "")
        if kind == "picture":
            v += 1
        elif kind == "sound":
            a += 1
    return v, a


def _refs(mob):
    out = []
    for t in mob.tracks:
        for sc in _source_clips(t.component):
            mid = str(sc.property_data.get("mob_id") or "")
            if mid and not mid.endswith("00000000.00000000.00000000") and mid not in out:
                out.append(mid)
    return out


def read_bin(path, with_media=True, with_refs=False):
    """Snapshot one bin. Never opens the original file for parsing."""
    check_read(path)
    name = os.path.splitext(os.path.basename(path))[0]
    now = dt.datetime.now().isoformat(timespec="seconds")
    tmp = tempfile.mkdtemp(prefix="binrunner-")
    try:
        copy = os.path.join(tmp, "snapshot.avb")
        shutil.copy2(path, copy)
        digest = sha256_file(copy)
        items, hidden = [], 0
        with avb.open(copy) as f:
            all_items = list(f.content.items)
            mobs = {str(i.mob.mob_id): i.mob for i in all_items}
            for bi in all_items:
                if not bi.user_placed:
                    hidden += 1
                    continue
                m = bi.mob
                v, a = _track_counts(m)
                it = Item(name=m.name or "", kind=_kind(m), mob_id=str(m.mob_id),
                          created=_ts(m.property_data.get("creation_time")),
                          modified=_ts(m.property_data.get("last_modified")),
                          length=int(m.length or 0), edit_rate=str(m.edit_rate or ""),
                          video_tracks=v, audio_tracks=a, color=_color(m))
                at = m.attributes or {}
                for k, fld in (("_IN", "mark_in"), ("_OUT", "mark_out")):
                    if isinstance(at.get(k), int):
                        setattr(it, fld, at[k])
                if with_media and it.kind == "clip":
                    it.media = [asdict(x) for x in _media_for(m, mobs)]
                elif with_media and with_refs and it.kind == "sequence":
                    # what the cut actually plays, resolved through the copies Avid keeps in THIS bin
                    it.media = [asdict(x) for x in _media_for(m, mobs) if x.kind == "linked"]
                if with_refs and it.kind in ("sequence", "group", "composition"):
                    it.refs = _refs(m)
                items.append(it)
        return BinSnapshot(path=path, name=name, sha256=digest, read_at=now,
                           items=items, hidden_mobs=hidden,
                           all_mob_ids=list(mobs) if with_refs else [])
    except Exception as e:
        return BinSnapshot(path=path, name=name, sha256="", read_at=now, items=[],
                           error=f"{type(e).__name__}: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
