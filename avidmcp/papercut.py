"""paper_cut_in (Phase 4, W1): a paper cut (ordered bites: interview + in/out) becomes a string-out sequence.

Writer proven by spike P1 (2026-11-17, MC 26.8, 4/4 in Avid): the whole bin is written offline with pyavb,
no keystrokes and no Avid step. Output is always a NEW bin holding one new sequence plus hidden copies of
only the mobs it references. Rules (avid-mcp-ae spikes/p1_papercut/RESULTS.md):
  - Sequence.length is computed: set component lists, never the length.
  - Tracks: TC1 + V1 + A1 + A2 + DescriptiveMetadata (what Avid-made cuts carry); the template's extra TC
    tracks hold scaled inner lengths and are dropped.
  - The template sequence itself never goes into the new bin; locators (_TMP_CRM) are removed with pop.
  - New bin: fresh bin UID, Finder type only (never another bin's BINSTATE_RSRC).
A plan row: {"interview": name, "in_f": frame, "len": frames, "label": text} (frames at the sequence rate).
"""
from __future__ import annotations
import contextlib, datetime, os
import avb
from avb.file import AVBFile
from avb.mobid import MobID
from . import avb_container, avb_integrity, cutwalk, seqcheck
from .mobid import norm_id

_KEEP = []
RATE_TOL = 0.005      # Avid stores 23.976 as 23.976 or 23.9765 depending on how the clip was made; 24 is 0.024 away


def same_rate(a, b):
    return abs(float(a) - float(b)) <= RATE_TOL


WANT = (("timecode", 1), ("picture", 1), ("sound", 1), ("sound", 2), ("DescriptiveMetadata", 1))


def _keep(o):
    _KEEP.append(o)
    try:
        o.mark_modified()
    except Exception:
        pass
    return o


def _walk(o, depth=0):
    yield o
    pd = getattr(o, "property_data", None)
    if pd is None or depth > 14:
        return
    for k in ("components", "tracks"):
        for x in list(pd.get(k) or []):
            yield from _walk(x, depth + 1)
    c = pd.get("component")
    if c is not None:
        yield from _walk(c, depth + 1)


def _root(mobs, m, depth=0):
    """MobID of the deepest source mob a master's first picture (else sound) clip reaches inside this bin."""
    for kind in ("picture", "sound"):
        for t in m.tracks:
            if t.media_kind != kind:
                continue
            for o in _walk(t):
                if type(o).__name__ == "SourceClip":
                    tgt = mobs.get(str(o.mob_id))
                    if tgt is not None and tgt is not m and depth < 6:
                        return _root(mobs, tgt, depth + 1)
    return str(m.mob_id)


USED = (("picture", 1), ("sound", 1), ("sound", 2))         # what every bite is cut from


def resolve(items, plan, prefer_suffix=".new.01", rate=None):
    """Map each plan row's interview name to ONE master. Prefer the managed transcode (<name>.new.01); if the
    names differ, pair through the shared root source mob. `rate`: the sequence's edit rate; a master that runs at
    another one is a problem (its frame numbers mean something else). Returns (rows, problems)."""
    mobs = {str(i.mob.mob_id): i.mob for i in items}
    masters = [m for m in mobs.values() if m.mob_type == "MasterMob" and any(t.media_kind == "picture" for t in m.tracks)]
    by_name, by_root = {}, {}
    for m in masters:
        by_name.setdefault(m.name, []).append(m)
        if (m.name or "").endswith(prefer_suffix):
            by_root.setdefault(_root(mobs, m), []).append(m)
    rows, problems, cache = [], [], {}
    for n, r in enumerate(plan):
        nm = r["interview"]
        if nm not in cache:
            pick, how = None, ""
            direct = by_name.get(nm + prefer_suffix, [])
            if len(direct) == 1:
                pick, how = direct[0], "name"
            else:
                roots = {_root(mobs, m) for m in by_name.get(nm, [])}
                cands = {str(x.mob_id): x for rt in roots for x in by_root.get(rt, [])}
                if len(cands) == 1:
                    pick, how = next(iter(cands.values())), "root"
                elif len(by_name.get(nm, [])) == 1 and not cands:
                    pick, how = by_name[nm][0], "original (no transcode)"
            cache[nm] = (pick, how)
        pick, how = cache[nm]
        if pick is None:
            problems.append({"row": n, "interview": nm, "problem": "no single master for this name"})
            continue
        used = {(t.media_kind, t.index): t.component for t in pick.tracks if (t.media_kind, t.index) in USED}
        if len(used) < len(USED) or any(c is None for c in used.values()):
            problems.append({"row": n, "interview": nm, "problem": "master lacks V1, A1 or A2"})
            continue
        off = {float(c.edit_rate) for c in used.values()}
        if rate is not None:
            off = {r for r in off if not same_rate(r, rate)}
        if off and (rate is not None or not same_rate(min(off), max(off))):
            problems.append({"row": n, "interview": nm, "problem": f"master runs at {sorted(off)}, the sequence at "
                             f"{float(rate) if rate is not None else 'one rate'}"})
            continue
        mlen = min(int(c.length) for c in used.values())     # the shortest of them: past its end there is no media
        if r["in_f"] < 0 or r["in_f"] + r["len"] > mlen or r["len"] <= 0:
            problems.append({"row": n, "interview": nm, "problem": f"range {r['in_f']}+{r['len']} outside master length {mlen}"})
            continue
        rows.append({**r, "row": n, "master": pick, "master_name": pick.name, "via": how})
    return rows, problems


def _filler(f, kind, n, rate):
    x = f.create.Filler(); x.media_kind = kind; x.length = n; x.edit_rate = rate
    try:
        x.attributes = None            # Avid writes Fillers with no attributes (seen in its P1 re-save)
    except Exception:
        pass
    return _keep(x)


def _clip(f, tmpl, kind, mob_id, track_id, start, length, rate):
    if tmpl is not None:
        c = tmpl.copy(f)
        a = c.property_data.get("attributes")
        if a is not None and "_TMP_CRM" in a:
            a.pop("_TMP_CRM")
    else:
        c = f.create.SourceClip(); c.media_kind = kind; c.edit_rate = rate
    c.mob_id = mob_id; c.track_id = track_id; c.start_time = start; c.length = length
    return _keep(c)


def _first_clip(m, kind):
    for t in m.tracks:
        if t.media_kind == kind:
            for o in _walk(t):
                if type(o).__name__ == "SourceClip":
                    return o
    return None


def build(source_bin, plan, out_path, name, template="INTERVIEWS_STRINGOUT", template_bin=None):
    """Write `out_path` (a NEW bin; refuses to overwrite) with sequence `name` built from `plan`.
    `source_bin` (never written) holds the interview masters. The Avid-made template sequence (format
    attributes are copied from it) is looked up in `template_bin` when given, else in `source_bin`."""
    if os.path.exists(out_path):
        raise FileExistsError(out_path)
    now = datetime.datetime.now().replace(microsecond=0)
    _KEEP.clear()                       # nothing of an earlier build that failed may reach this file
    with avb.open(source_bin) as f, (avb.open(template_bin) if template_bin else contextlib.nullcontext()) as tf:
        items = list(f.content.items)
        t_items = list(tf.content.items) if tf is not None else items
        mobs = {str(i.mob.mob_id): i.mob for i in items}
        tm = next((i.mob for i in t_items if i.mob.name == template and i.mob.mob_type == "CompositionMob"), None)
        if tm is None:
            return {"ok": False, "problems": [{"problem": f"template sequence {template!r} not in {os.path.basename(template_bin or source_bin)}"}]}
        rows, problems = resolve(items, plan, rate=tm.edit_rate)
        if problems:
            return {"ok": False, "problems": problems, "resolved": len(rows), "rows": len(plan)}
        g = AVBFile()
        gb = _keep(g.content)
        # hidden copies of every mob the plan reaches, once each
        chain = {}

        def reach(m):
            k = str(m.mob_id)
            if k in chain:
                return
            chain[k] = m
            for o in _walk(m):
                if type(o).__name__ == "SourceClip" and str(o.mob_id) in mobs:
                    reach(mobs[str(o.mob_id)])
        for r in rows:
            reach(r["master"])
        new_items = []
        for m in chain.values():
            it = g.create.BinItem(); it.mob = _keep(m.copy(g)); it.x = -30000; it.y = -30000; it.keyframe = 0; it.user_placed = False
            new_items.append(_keep(it))
        # the sequence: copy the Avid-made template for its format attributes, then replace its content
        vt = _first_clip(tm, "picture")
        seq = tm.copy(g)
        seq.mob_id = MobID.new(); seq.name = name; seq.creation_time = now; seq.last_modified = now
        _keep(seq)
        for o in _walk(seq):
            a = o.property_data.get("attributes") if hasattr(o, "property_data") else None
            if a is not None and "_TMP_CRM" in a:
                a.pop("_TMP_CRM"); _keep(a); _keep(o)
        rate = seq.edit_rate
        total = sum(r["len"] for r in rows)
        seq.tracks = [t for t in seq.tracks if (t.media_kind, t.index) in WANT]
        if len(seq.tracks) != len(WANT):
            return {"ok": False, "problems": [{"problem": f"template lacks tracks {WANT}"}]}
        seq.length = total
        sa = seq.property_data.get("session_attrs")
        if sa is not None:
            sa["_VIS_START"] = 0; sa["_VIS_END"] = total; _keep(sa)
        for t in seq.tracks:
            c = t.component; _keep(t); _keep(c)
            key = (t.media_kind, t.index)
            if type(c).__name__ != "Sequence" and key in (("picture", 1), ("sound", 1), ("sound", 2)):
                c = g.create.Sequence(edit_rate=rate, media_kind=c.media_kind)      # an empty Avid track holds one bare filler
                t.component = _keep(c)
            if type(c).__name__ != "Sequence":
                c.length = total
            elif key in (("picture", 1), ("sound", 1), ("sound", 2)):
                kind, tid = key[0], (1 if key[0] == "picture" else key[1])
                clips = [_clip(g, vt if kind == "picture" else None, kind, r["master"].mob_id, tid, r["in_f"], r["len"], rate) for r in rows]
                c.components = [_filler(g, kind, 0, rate)] + clips + [_filler(g, kind, 0, rate)]
            else:
                c.components = [_filler(g, c.media_kind, total, rate)]
        it = g.create.BinItem(); it.mob = seq; it.x = 100; it.y = 100; it.keyframe = 0; it.user_placed = True
        new_items.append(_keep(it))
        gb.items = new_items
        seq_id = str(seq.mob_id)
        g.write(out_path)
        _KEEP.clear()
    avb_container.copy_type_only(out_path)
    rec = {"bin": out_path, "sequence": name, "mob_id": seq_id, "bites": len(rows), "frames": total,
           "hidden_mobs": len(chain), "masters": sorted({r["master_name"] for r in rows}),
           "via": sorted({f"{r['interview']} -> {r['master_name']} ({r['via']})" for r in rows})}
    rec["verify"] = verify(out_path, seq_id, rows)
    rec["ok"] = rec["verify"]["ok"]
    return rec


def verify(path, seq_id, rows):
    """Gates: Avid-shaped container, no shared objects, equal track lengths, and an independent read-back
    (cutwalk) of every bite on V1/A1/A2 against the plan."""
    out = {"container": avb_container.check(path).get("ok"),
           "shared_objects": len(avb_integrity.shared(avb_integrity.owner_map(path))),
           "bin_uid": avb_container.bin_uid(path)}
    with avb.open(path) as f:
        m = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(seq_id))
        lens = {int(t.component.length) for t in m.tracks}
        out["lengths_equal"] = lens == {int(m.length)}
        out["visible_items"] = [i.mob.name for i in f.content.items if i.user_placed]
    w = cutwalk.walk(path, seq_id)
    bad = []
    for trk in ("V1", "A1", "A2"):
        uses = [u for u in w["uses"] if u["track"] == trk]
        if len(uses) != len(rows):
            bad.append(f"{trk}: {len(uses)} clips, plan {len(rows)}"); continue
        pos = 0
        for u, r in zip(uses, rows):
            if (u["rec"], u["len"], u["src_in"]) != (pos, r["len"], r["in_f"]) or norm_id(u["mob"]) != norm_id(str(r["master"].mob_id)):
                bad.append(f"{trk} row {r['row']}: got rec {u['rec']} len {u['len']} in {u['src_in']}, want rec {pos} len {r['len']} in {r['in_f']}")
            pos += r["len"]
    out["readback_mismatches"] = bad[:10]
    rules = seqcheck.check_file(path)                    # Avid's own sequence rules + one holder per object
    out["avid_rules"] = rules["by_rule"] or "pass"
    if not rules["ok"]:
        out["avid_rule_findings"] = rules["findings"][:10]
    out["ok"] = (bool(out["container"]) and out["shared_objects"] == 0 and out["lengths_equal"] and not bad
                 and rules["ok"])
    return out
