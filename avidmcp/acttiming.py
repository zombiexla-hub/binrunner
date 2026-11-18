"""act_timing (Phase 3, R0): act lengths and TRT against the show's format sheet.

Acts come from, in order: (1) the bible `format.acts` names matched to sequences in CURRENT CUT
(e.g. SHOW_101_ACT1 ... or 'ACT 2' anywhere in the name), (2) act breaks inside one cut = stretches where NO track
plays anything for >= `break_seconds` (black + silence), (3) the whole cut as one act.
Format sheet (bible): format: {trt: '42:00', trt_tolerance: '0:05', acts: [{name: TEASE, min: '1:30', max: '3:00'}, ...]}
Without one, TRT is checked against show.final_length when the bible records it.
"""
import os, re, time

from . import bible as biblemod, binread, project as proj, store
from .cutwalk import walk
from .output import find_sequence, fps_of, frames_to_tc


def to_frames(s, fps):
    """'M:SS', 'M:SS:FF' (Avid's duration style: '7:24:04' = 7 min 24 s 4 fr), 'H:MM:SS:FF' or seconds -> frames."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return int(round(s * fps))
    parts = [int(p) for p in re.split(r"[:;]", str(s).strip())]
    if len(parts) == 4:
        h, m, sec, ff = parts
        return ((h * 60 + m) * 60 + sec) * int(round(fps)) + ff
    if len(parts) == 3:
        m, sec, ff = parts
        return (m * 60 + sec) * int(round(fps)) + ff
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return int(round(sec * fps))


def breaks(uses, length, min_frames):
    """Gaps where nothing plays on any track, >= min_frames, not at the head or tail -> [(start, end)]."""
    iv = sorted((u["rec"], u["rec"] + u["len"]) for u in uses if u["len"] > 0)
    gaps, cur = [], 0
    for a, z in iv:
        if a - cur >= min_frames and cur > 0:
            gaps.append((cur, a))
        cur = max(cur, z)
    return [g for g in gaps if g[1] < length]


def split_acts(length, gaps):
    acts, a = [], 0
    for g0, g1 in gaps:
        acts.append((a, g0))
        a = g1
    acts.append((a, length))
    return acts


def judge(acts, fmt, fps, nominal, by_name=False):
    """acts: [(name, frames)] -> rows with verdicts against fmt['acts']: by name for named act sequences,
    by order for acts found from breaks (their 'ACT n' names are placeholders)."""
    spec = fmt.get("acts") or []
    rows = []
    for i, (name, fr) in enumerate(acts):
        sp = (next((x for x in spec if str(x.get("name", "")).lower() == str(name).lower()), None) if by_name else None) \
            or (spec[i] if i < len(spec) else {})
        lo, hi = to_frames(sp.get("min"), fps), to_frames(sp.get("max"), fps)
        v = "ok"
        if lo is not None and fr < lo:
            v = f"SHORT by {frames_to_tc(lo - fr, nominal)}"
        elif hi is not None and fr > hi:
            v = f"LONG by {frames_to_tc(fr - hi, nominal)}"
        rows.append({"act": sp.get("name") or name, "length": frames_to_tc(fr, nominal), "frames": fr,
                     "min": sp.get("min"), "max": sp.get("max"), "verdict": v if (lo is not None or hi is not None) else "no target"})
    return rows


def act_timing(project, sequence=None, break_seconds=1.0):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    b = biblemod.load(name) or {}
    fmt = b.get("format") or {}
    bin_path, item, _ = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    acts, source = [], "whole cut"
    names = [str(x.get("name")) for x in fmt.get("acts") or [] if x.get("name")]
    if names and not sequence:
        seqs = [i for i in binread.read_bin(bin_path, with_media=False).items if i.kind == "sequence"]
        for n in names:
            hit = next((i for i in seqs if re.search(r"(^|[_\s.-])" + re.escape(n).replace(r"\ ", r"[\s_]?") + r"($|[_\s.-])", i.name, re.I)), None)
            if hit:
                acts.append((n, hit.length))
        if acts:
            source = "act sequences in the cut bin"
    if not acts:
        w = walk(bin_path, item.mob_id)
        gaps = breaks(w["uses"], w["length"], int(round(break_seconds * fps)))
        spans = split_acts(w["length"], gaps)
        acts = [(f"ACT {i}", z - a) for i, (a, z) in enumerate(spans, 1)]
        source = f"{len(gaps)} act break(s) found (black + silence >= {break_seconds:g} s)" if gaps else "whole cut (no act breaks)"
    rows = judge(acts, fmt, fps, nominal, by_name=source.startswith("act sequences"))
    trt = sum(r["frames"] for r in rows) if source.startswith("act sequences") else item.length
    target = fmt.get("trt") or (b.get("show") or {}).get("final_length")
    tol = to_frames(fmt.get("trt_tolerance") or 0, fps) or 0
    tv = None
    if target:
        tf = to_frames(target, fps)
        d = trt - tf
        tv = "ok" if abs(d) <= tol else (f"LONG by {frames_to_tc(d, nominal)}" if d > 0 else f"SHORT by {frames_to_tc(-d, nominal)}")
    out = {"project": name, "sequence": item.name, "acts_from": source, "acts": rows, "trt": frames_to_tc(trt, nominal),
           "trt_target": target, "trt_verdict": tv, "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "act_timing", name, t0, tv in (None, "ok") and all(r["verdict"] in ("ok", "no target") for r in rows),
                  f"TRT {out['trt']} vs {target}: {tv}", {})
    return out
