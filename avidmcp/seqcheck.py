"""Avid's own sequence rules, checked offline on a bin file (read-only).

Media Composer does not validate a sequence when it loads a bin. Its checker runs only from the Console
(CheckSequences / RepairSequences / CheckAndRepairMob) or after each edit when WatchSequence is on, so a sequence
that breaks these rules opens fine and fails later, usually as a crash. This module mirrors the rules that can be
read from the bin file; every one holds on every Avid-written sequence it has been run against.

Structure (what Avid's checker reports as a "Problem"):
  T1  a track has a component (or a control code), and the component is a segment, never a transition
  T2  every track of a sequence is as long as the sequence (top level only: nested groups may differ)
  T3  a filler proxy is a segment and is not filler
  S1  a track's sequence starts and ends with filler
  S2  no zero-length segment except the first and the last
  S3  a transition sits between two segments
  S4  no sequence directly inside a sequence
  S5  every component has its sequence's media kind and edit rate
  S7  a transition is no longer than either neighbour, and a segment is at least as long as its transitions together
Ownership (what the dispose path assumes; breaking it is a double free when the bin closes):
  O1  an object held by a track (component, attributes, session attributes, filler proxy, bob) or by a component
      (attributes, session attributes, parameter list, precompute, bobs, sub-components) has ONE holder in the bin

Not mirrored (in-memory state only): parent / sub-id links, the offset tree, edit nesting, precompute length.
"""
from __future__ import annotations

import collections
import os
import shutil
import tempfile

import avb
from avb.components import Filler, Sequence
from avb.core import AVBObject, AVBPropertyData, AVBRefList
from avb.trackgroups import TrackGroup, TransitionEffect

from .paths import check_read

NODE = (AVBObject, AVBPropertyData, AVBRefList)       # AVBRefList: stored lists such as ParameterList
TRACK_SLOTS = ("component", "attributes", "session_attr", "filler_proxy", "bob_data")
COMP_SLOTS = ("attributes", "session_attrs", "param_list", "precomputed", "left_bob", "right_bob")
RULES = {"T1": "track without a segment", "T2": "track length differs from the sequence", "T3": "bad filler proxy",
         "S1": "sequence does not start and end with filler", "S2": "zero-length segment",
         "S3": "transition not between two segments", "S4": "sequence inside a sequence",
         "S5": "media kind or edit rate differs from the sequence", "S7": "transition longer than a neighbour",
         "O1": "object with more than one holder"}


def _trans(c):
    return isinstance(c, TransitionEffect)


def _len(c):
    try:
        return int(c.length)
    except Exception:
        return None


def _get(o, name):
    try:
        return o.property_data.get(name)
    except Exception:
        return None


def _iid(o):
    try:
        return o.instance_id
    except Exception:
        return None


def _sequence(seq, where, out):
    comps = list(_get(seq, "components") or [])
    if not comps:
        out.append(("S1", where, "empty sequence"))
        return
    for end, c in (("start", comps[0]), ("end", comps[-1])):
        if not isinstance(c, Filler):
            out.append(("S1", where, f"does not {end} with filler ({type(c).__name__})"))
    kind, rate = _get(seq, "media_kind_id"), _get(seq, "edit_rate")
    last = len(comps) - 1
    for i, c in enumerate(comps):
        prev, nxt = (comps[i - 1] if i else None), (comps[i + 1] if i < last else None)
        if _trans(c):
            if prev is None or nxt is None or _trans(prev) or _trans(nxt):
                out.append(("S3", f"{where}/{i}", "transition is not between two segments"))
            else:
                for n in (prev, nxt):
                    if _len(c) is not None and _len(n) is not None and _len(c) > _len(n):
                        out.append(("S7", f"{where}/{i}", f"transition of {_len(c)} beside a segment of {_len(n)}"))
        else:
            if _len(c) == 0 and 0 < i < last:
                out.append(("S2", f"{where}/{i}", f"zero-length {type(c).__name__}"))
            both = sum(_len(n) or 0 for n in (prev, nxt) if n is not None and _trans(n))
            if both and _len(c) is not None and both > _len(c):
                out.append(("S7", f"{where}/{i}", f"segment of {_len(c)} under transitions of {both}"))
            if isinstance(c, Sequence):
                out.append(("S4", f"{where}/{i}", "sequence directly inside a sequence"))
        if _get(c, "media_kind_id") != kind:
            out.append(("S5", f"{where}/{i}", f"{type(c).__name__} media kind {_get(c, 'media_kind_id')} in a sequence of {kind}"))
        r = _get(c, "edit_rate")
        if r is not None and rate is not None and float(r) != float(rate):
            out.append(("S5", f"{where}/{i}", f"{type(c).__name__} edit rate {r} in a sequence at {rate}"))
        _walk(c, f"{where}/{i}", out, top=False)


def _walk(c, where, out, top):
    if isinstance(c, Sequence):
        _sequence(c, where, out)
    elif isinstance(c, TrackGroup) and not _trans(c):       # a transition's two tracks are empty by design
        for n, t in enumerate(_get(c, "tracks") or []):
            td = t.property_data
            tw = f"{where}/track {td.get('index', n + 1)}"
            comp = td.get("component")
            if comp is None:
                if not td.get("control_code"):
                    out.append(("T1", tw, "no component and no control code"))
                continue
            if _trans(comp):
                out.append(("T1", tw, "the track's component is a transition"))
            if top and _len(comp) is not None and _len(c) is not None and _len(comp) != _len(c):
                out.append(("T2", tw, f"track is {_len(comp)} long, the sequence {_len(c)}"))
            fp = td.get("filler_proxy")
            if fp is not None and (isinstance(fp, Filler) or _trans(fp)):
                out.append(("T3", tw, f"filler proxy is {type(fp).__name__}"))
            _walk(comp, tw, out, top=False)


def check_mob(mob):
    """Structure findings for one composition: [(rule, where, what)]."""
    out = []
    _walk(mob, mob.name or "?", out, top=True)
    return out


def shared(mobs):
    """Ownership findings across a bin's mobs: [(rule, where, what)] for every object with more than one holder."""
    held = collections.defaultdict(list)
    seen = set()

    def hold(v, where, slot):
        if isinstance(v, NODE) and _iid(v) is not None:
            held[_iid(v)].append((where, slot, type(v).__name__))
            return True
        return False

    def comp(c, where):
        if not isinstance(c, AVBObject) or _iid(c) in seen:
            return
        seen.add(_iid(c))
        for s in COMP_SLOTS:
            hold(_get(c, s), where, s)
        for i, x in enumerate(_get(c, "components") or []):
            if hold(x, where, "components"):
                comp(x, f"{where}/{i}")
        for n, t in enumerate(_get(c, "tracks") or []):
            td = t.property_data
            tw = f"{where}/track {td.get('index', n + 1)}"
            for s in TRACK_SLOTS:
                if hold(td.get(s), tw, s) and s in ("component", "filler_proxy"):
                    comp(td.get(s), tw)

    for m in mobs:
        comp(m, m.name or "?")
    out = []
    for refs in held.values():
        if len(refs) > 1:
            out.append(("O1", refs[0][0], f"{refs[0][2]} ({refs[0][1]}) is also held by "
                        + "; ".join(f"{w} ({s})" for w, s, _ in refs[1:4])))
    return out


def check_file(path, only=None):
    """Check every composition in a bin file (a private copy is parsed; the bin itself is never opened).

    only: a sequence name, to report structure findings for that one (ownership is always bin-wide).
    """
    check_read(path)
    tmp = tempfile.mkdtemp(prefix="binrunner-seqcheck-")
    try:
        copy = os.path.join(tmp, "bin.avb")
        shutil.copy2(path, copy)
        found, n = [], 0
        with avb.open(copy) as f:
            mobs = list(f.content.mobs)
            for m in mobs:
                if getattr(m, "mob_type", None) != "CompositionMob" or (only and m.name != only):
                    continue
                n += 1
                found += [(r, m.name, w, what) for r, w, what in check_mob(m)]
            found += [(r, None, w, what) for r, w, what in shared(mobs)]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    by = collections.Counter(r for r, *_ in found)
    return {"ok": not found, "bin": os.path.basename(path), "sequences": n, "by_rule": dict(by),
            "findings": [{"rule": r, "means": RULES[r], "sequence": s, "where": w, "what": what}
                         for r, s, w, what in found[:200]], "more": max(0, len(found) - 200)}


def check_project(project, bin_name=None, sequence=None):
    """Every bin of a project (Trash excluded), or one bin; optionally one sequence by name."""
    import time
    from . import project as proj
    t0 = time.time()
    root = proj.find_project(project)
    paths = [proj.resolve_bin(project, bin_name)] if bin_name else [b["path"] for b in proj.list_bins(project)]
    n, by, found, unread = 0, collections.Counter(), [], []
    for p in paths:
        try:
            r = check_file(p, only=sequence)
        except Exception as e:                      # one unreadable bin must not hide the others
            unread.append({"bin": os.path.relpath(p, root), "error": f"{type(e).__name__}: {str(e)[:120]}"})
            continue
        n += r["sequences"]
        by.update(r["by_rule"])
        found += [{**f, "bin": os.path.relpath(p, root)} for f in r["findings"]]
    return {"project": os.path.basename(root), "ok": not found and not unread, "bins": len(paths), "sequences": n,
            "by_rule": dict(by), "findings": found[:60], "more": max(0, len(found) - 60), "unreadable": unread,
            "rules": RULES, "seconds": round(time.time() - t0, 1)}
