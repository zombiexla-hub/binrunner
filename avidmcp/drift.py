"""duplicate_drift: does the duplicate project still hold the real project's cuts? (2026-11-13)

Found the hard way: on 11-02 a stray keystroke changed the duplicate project's live cut (V6 effects pushed past the end, +780
frames) and every export from the duplicate for 11 days came from a damaged cut. This compares every sequence that exists in
BOTH projects (matched by mob id, so Binrunner's renames don't matter) by its edit structure: per track, the
component classes, positions and lengths, and the source mob of every clip. Read-only; bins read from private copies.
"""
import glob, hashlib, os, shutil, tempfile

import avb

from . import project as proj
from .mobid import norm_id


def _sig_tracks(m):
    out = {}
    for t in m.tracks:
        comp = t.component
        lab = f"{getattr(t, 'media_kind', '?')}{t.index}"
        rows, pos = [], 0
        for c in (comp.components if hasattr(comp, "components") else [comp]):
            n = type(c).__name__
            ln = int(getattr(c, "length", 0) or 0)
            mid = ""
            pd = getattr(c, "property_data", {}) or {}
            if n == "SourceClip":
                mid = norm_id(str(pd.get("mob_id") or ""))
            rows.append((n, pos, ln, mid))
            pos += -ln if "Transition" in n else ln
        out[lab] = rows
    return out


def _sequences(root):
    seqs = {}
    tmp = tempfile.mkdtemp(prefix="binrunner-drift-")
    try:
        for p in glob.glob(os.path.join(glob.escape(root), "**", "*.avb"), recursive=True):
            if os.path.basename(p).startswith("._") or os.sep + "Trash" + os.sep in p:
                continue
            c = os.path.join(tmp, "b.avb")
            shutil.copy2(p, c)
            try:
                with avb.open(c) as f:
                    for it in f.content.items:
                        m = it.mob
                        if m.mob_type == "CompositionMob" and getattr(m, "usage", None) in (None, "Usage_TopLevel", "TopLevel") \
                                or m.mob_type == "CompositionMob":
                            tr = _sig_tracks(m)
                            if not any(k.startswith("picture") or k.startswith("sound") for k in tr):
                                continue
                            h = hashlib.sha1(repr(sorted(tr.items())).encode()).hexdigest()[:12]
                            seqs.setdefault(norm_id(str(m.mob_id)), []).append(
                                {"name": m.name, "bin": os.path.relpath(p, root)[:-4], "hash": h, "tracks": tr,
                                 "length": max((sum(r[2] if "Transition" not in r[0] else -r[2] for r in v) for v in tr.values()), default=0)})
            except Exception:
                continue
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return seqs


def duplicate_drift(duplicate, real):
    sr, rr = proj.find_project(duplicate), proj.find_project(real)
    a, b = _sequences(sr), _sequences(rr)
    both = sorted(set(a) & set(b))
    drift = []
    for m in both:
        sa, sb = a[m][0], b[m][0]
        if sa["hash"] != sb["hash"]:
            tracks = [k for k in sa["tracks"] if sa["tracks"][k] != sb["tracks"].get(k)]
            drift.append({"duplicate_name": sa["name"], "real_name": sb["name"], "duplicate_bin": sa["bin"],
                          "length": [sa["length"], sb["length"]], "tracks_changed": tracks[:12], "n_tracks_changed": len(tracks)})
    return {"duplicate": os.path.basename(sr), "real": os.path.basename(rr), "compared": len(both),
            "drifted": len(drift), "drift": drift, "ok": not drift}
