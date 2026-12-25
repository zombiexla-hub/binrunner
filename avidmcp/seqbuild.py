"""Make new sequences out of existing ones, offline: open private copies of bins, clone a sequence, give its tracks new
content, write everything into one new bin, check it. Used by every tool that recuts or mixes (never on a project's own file)."""
from __future__ import annotations
import datetime as dt, os, shutil, tempfile

import avb
from avb.file import AVBFile
from avb.mobid import MobID

from . import avb_container, avb_integrity, binread, papercut, project as proj, seqcheck
from .mobid import norm_id

# what a trim can go through safely: anything else (speed changes, nested cuts) is reported and left out
SIMPLE = {"SourceClip", "TrackEffect", "PanVolumeEffect", "Selector", "Sequence", "Filler", "Track", "TrackRef"}
tname = lambda o: type(o).__name__


def find_sequence(project, name, bin=None):
    """(bin path, item) of the one sequence called `name`: the exact name first, then a part of it. Duplicate copies of a
    project's bins and the Trash are not searched."""
    want, rows = name.lower(), {}
    paths_ = [proj.resolve_bin(project, bin)] if bin else [b["path"] for b in proj.list_bins(project)
                                                           if not b["trash"] and "_DUPLICATES" not in b["bin"]]
    for p in paths_:
        for it in binread.read_bin(p, with_media=False).to_dict()["items"]:
            if it["kind"] == "sequence" and want in it["name"].lower():
                rows.setdefault(it["mob_id"], (p, it))
    rows = list(rows.values())
    rows = [r for r in rows if r[1]["name"].lower() == want] or rows
    if not rows:
        raise LookupError(f"no sequence called {name!r} in this project")
    if len(rows) > 1:
        raise LookupError(f"{name!r} fits several sequences, name one or give its bin: "
                          f"{sorted({r[1]['name'] + ' in ' + os.path.basename(r[0])[:-4] for r in rows})[:12]}")
    return rows[0]


def exact_rate(rate):
    r = float(rate)
    for n in (24, 30, 60, 48, 120):
        if abs(r - n * 1000 / 1001) < papercut.RATE_TOL:
            return n * 1000 / 1001
    return r


def parts(track):
    """[(start, length, component)] of a track, without filler; a transition's overlap is taken off the running position."""
    c, pos, out = track.component, 0, []
    for x in (c.components if tname(c) == "Sequence" else [c]):
        n = int(x.length)
        if tname(x) == "TransitionEffect":
            pos -= n
            continue
        if n and tname(x) != "Filler":
            out.append((pos, n, x))
        pos += n
    return out


def why_not_trimmable(seg):
    for o in papercut._walk(seg):
        if tname(o) not in SIMPLE:
            return f"{tname(o)} (a speed change or another effect that a trim would break)"
        if tname(o) == "Sequence" and sum(1 for c in o.components if int(c.length) and tname(c) != "Filler") > 1:
            return "a nested edit"
    if not any(tname(o) == "SourceClip" for o in papercut._walk(seg)):
        return "no clip inside"
    return None


def clip_of(seg):
    return next((o for o in papercut._walk(seg) if tname(o) == "SourceClip"), None)


class Build:
    """with Build(out_path) as b: src = b.open(bin); seq = b.clone(src, mob, name); ...; b.write()"""

    def __init__(self, out_path):
        if os.path.exists(out_path):
            raise FileExistsError(out_path)
        self.path, self.files, self.hidden, self.new = out_path, {}, {}, []
        self.work = tempfile.mkdtemp(prefix="seqbuild-", dir=os.path.dirname(os.path.abspath(out_path)))
        self.g = AVBFile()
        self.keep = papercut._keep
        papercut._KEEP.clear()
        self.bin = self.keep(self.g.content)
        self.now = dt.datetime.now().replace(microsecond=0)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for f, _m in self.files.values():
            f.close()
        papercut._KEEP.clear()
        shutil.rmtree(self.work, ignore_errors=True)

    def open(self, path):
        """The bin's mobs by id, read from a private copy."""
        if path not in self.files:
            f = avb.open(shutil.copy2(path, os.path.join(self.work, f"{len(self.files)}.avb")))
            self.files[path] = (f, {norm_id(str(i.mob.mob_id)): i.mob for i in f.content.items})
        return self.files[path][1]

    def carry(self, mobs, root):
        """Take every clip `root` plays, down to its media, into the new bin as a hidden reference."""
        for o in papercut._walk(root):
            if tname(o) == "SourceClip":
                k = norm_id(str(o.mob_id))
                if k in mobs and k not in self.hidden:
                    self.hidden[k] = mobs[k]
                    self.carry(mobs, mobs[k])

    def clone(self, mob, name):
        seq = mob.copy(self.g)
        seq.mob_id = MobID.new(); seq.name = name; seq.creation_time = seq.last_modified = self.now
        self.new.append(self.keep(seq))
        return seq

    def filler(self, kind, n, rate):
        return papercut._filler(self.g, kind, n, rate)

    def trimmed(self, seg, offset, length):
        """A copy of a segment that plays `length` frames from `offset` frames into it."""
        c = seg.copy(self.g)
        for o in papercut._walk(c):
            if tname(o) == "SourceClip":
                o.start_time = int(o.start_time) + offset
            if tname(o) not in ("Track", "TrackRef", "Sequence") and int(getattr(o, "length", 0) or 0):
                o.length = length
            if tname(o) in ("TrackEffect", "PanVolumeEffect", "Selector"):
                o.property_data["precomputed"] = None                     # its render covers the old range
            self.keep(o)
        return c

    def cut_out(self, track, ranges, rate):
        """New content for a track: what it plays inside each (start, end), one after the other, filler where it is empty."""
        out, segs = [], parts(track)
        for a, z in ranges:
            pos = a
            for start, n, seg in segs:
                lo, hi = max(pos, start), min(z, start + n)
                if hi <= lo:
                    continue
                if lo > pos:
                    out.append(self.filler(track.media_kind, lo - pos, rate))
                if why_not_trimmable(seg) and (lo, hi) != (start, start + n):
                    raise ValueError(f"a segment at frame {start} cannot be trimmed: {why_not_trimmable(seg)}")
                out.append(self.trimmed(seg, lo - start, hi - lo) if (lo, hi) != (start, start + n) else self.whole(seg))
                pos = hi
            if pos < z:
                out.append(self.filler(track.media_kind, z - pos, rate))
        return out

    def whole(self, seg):
        c = seg.copy(self.g)
        for o in papercut._walk(c):
            self.keep(o)
        return c

    def lay(self, seq, track, comps, rate):
        c = self.g.create.Sequence(edit_rate=rate, media_kind=track.media_kind)
        c.components = [self.filler(track.media_kind, 0, rate)] + comps + [self.filler(track.media_kind, 0, rate)]
        track.component = self.keep(c)
        self.keep(track)

    def set_length(self, seq, total, laid=()):
        """The sequence is `total` frames; every track not in `laid` becomes empty (timecode keeps running)."""
        rate = seq.edit_rate
        seq.length = total
        for t in seq.tracks:
            if t in laid:
                continue
            c = t.component
            self.keep(t)
            if t.media_kind == "timecode" and tname(c) != "Sequence":
                c.length = total
                self.keep(c)
            else:
                self.lay(seq, t, [self.filler(t.media_kind, total, rate)], rate)
        sa = seq.property_data.get("session_attrs")
        if sa is not None:
            sa["_VIS_START"] = 0; sa["_VIS_END"] = total; self.keep(sa)
        at = seq.property_data.get("attributes")
        if at is not None:
            for k in ("_IN", "_OUT", "_USER_POS"):
                if k in at:
                    at.pop(k)
            self.keep(at)

    def write(self):
        items = []
        for m in self.hidden.values():
            it = self.g.create.BinItem()
            it.mob = self.keep(m.copy(self.g)); it.x = it.y = -30000; it.keyframe = 0; it.user_placed = False
            items.append(self.keep(it))
        for n, m in enumerate(self.new):
            it = self.g.create.BinItem()
            it.mob = m; it.x = 100; it.y = 100 + 40 * n; it.keyframe = 0; it.user_placed = True
            items.append(self.keep(it))
        self.bin.items = items
        ids = [str(m.mob_id) for m in self.new]
        self.g.write(self.path)
        avb_container.copy_type_only(self.path)
        return ids


def check(path):
    """The checks every built bin must pass, whatever is in it."""
    rules = seqcheck.check_file(path)
    out = {"container": bool(avb_container.check(path).get("ok")),
           "shared_objects": len(avb_integrity.shared(avb_integrity.owner_map(path))), "avid_rules": rules["by_rule"] or "pass"}
    lengths = []
    with avb.open(path) as f:
        for i in f.content.items:
            if i.user_placed and i.mob.mob_type == "CompositionMob" and {int(t.component.length) for t in i.mob.tracks} != {int(i.mob.length)}:
                lengths.append(i.mob.name)
    out["uneven_tracks"] = lengths
    out["ok"] = out["container"] and not out["shared_objects"] and rules["ok"] and not lengths
    return out
