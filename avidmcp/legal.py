"""legal_log (Phase 3, R0): what legal / clearances must look at in this cut, with record timecodes.

  1 flags     the bible's legal flags, searched in the interview transcripts and LOCATED in the cut: a flagged
              line is 'in the cut' only if the cut plays that stretch of the interview (cut segment -> source
              chain -> original file -> transcript time). Lines that never made the cut are listed apart.
  2 releases  every cast member the cut shows or plays, with the bible release status (anything but RELEASED = error)
  3 footage   third-party pictures: social / YouTube / stock pulls (by folder and by downloader name patterns)
  4 music     commercial recordings and explicit versions, from the cue sheet
Saved locators are not read yet (Avid keeps unsaved ones in memory only; Cmd-S first). Report file only.
"""
import datetime as dt, os, re, time

from . import bible as biblemod, binread, project as proj, store
from .cutwalk import walk, source_files, per_source, origin, mob_index, nfc
from .output import find_sequence, fps_of, frames_to_tc
from .mobid import norm_id
from .pull import load_transcripts, _terms, _hit, is_interviewer, _cast_match

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
STEM = re.compile(r"(\.new\.\d+|\.Transcoded\.\d+|\.\w{3,4})+$")
THIRD_DIRS = ["socialmedia", "social media", "stockfootage", "stock footage", "stock", "archival", "youtube", "instagram", "tiktok"]
DOWNLOADER = re.compile(r"SnapInsta|_[A-Za-z0-9_-]{11}_(prores|dnxhr|dnxhd|audio48k)|^[A-Za-z0-9._]+_[A-Za-z0-9_-]{11}(\.|$)")
STOP = {"allegation", "allegations", "mention", "mentions", "line", "lines", "passage", "passages", "story", "comment", "comments"}


def flag_spec(f, cast):
    """bible flag (str or {flag, terms, who}) -> (label, query, who). A plain string becomes a query from its
    distinctive words: a cast name in it becomes `who`; generic words (allegation, mention, line...) drop."""
    if isinstance(f, dict):
        return str(f.get("flag") or f.get("terms")), f.get("terms") or "", f.get("who")
    label = str(f)
    words = re.findall(r"[A-Za-z][A-Za-z'-]+", label)
    who = None
    keep = []
    for w in words:
        base = re.sub(r"'s$", "", w)
        if any(base.lower() in {str(c.get("name", "")).split(" ")[0].lower(), str(c.get("code", "")).lower()} for c in cast):
            who = who or base
        elif base.lower() not in STOP and len(base) >= 4:
            keep.append(base.lower())
    return label, " ".join(keep), who


def _interview_map(root, transcripts):
    """original file path -> (transcript stem, seconds at that clip's start), from the interviews bin."""
    try:
        ivb = proj.resolve_bin(root, "INTERVIEWS")
    except (FileNotFoundError, LookupError):
        return {}
    mobs, close = mob_index(ivb)
    out = {}
    try:
        for it in binread.read_bin(ivb, with_media=False).items:
            stem = STEM.sub("", it.name)
            if it.kind != "clip" or stem not in transcripts:
                continue
            o = origin(mobs, norm_id(it.mob_id), 0)
            if o and o[0] not in out:
                out[o[0]] = (stem, o[1])
    finally:
        close()
    return out


def cut_interview_spans(bin_path, walked, ivmap, fps):
    """[(stem, a_s, z_s, rec_frame)] for every sound segment that plays an interview."""
    mobs, close = mob_index(bin_path)
    spans = []
    try:
        for u in walked["uses"]:
            if not u["track"].startswith("A"):
                continue
            o = origin(mobs, u["mob"], u["src_in"])
            if o and o[0] in ivmap:
                stem, base = ivmap[o[0]]
                a = o[1] - base
                spans.append((stem, a, a + u["len"] / fps, u["rec"]))
    finally:
        close()
    return spans


def locate(hits, spans, fps):
    """hits [(stem, t_start, t_end, text)] -> (in_cut rows with record frame, not_in_cut rows)."""
    inn, out = [], []
    for stem, t0, t1, text in hits:
        where = [(rec + int(round((max(t0, a) - a) * fps)), a, z) for s, a, z, rec in spans
                 if s == stem and t1 > a + 0.2 and t0 < z - 0.2]
        if where:
            inn.append({"interview": stem, "t": round(t0, 1), "rec": min(w[0] for w in where), "times_in_cut": len(where), "text": text})
        else:
            out.append({"interview": stem, "t": round(t0, 1), "text": text})
    return inn, out


def _hms(s):
    s = int(s)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def legal_log(project, sequence=None, write_file=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    b = biblemod.load(name) or {}
    cast = b.get("cast") or []
    legal = b.get("legal") or {}
    bin_path, item, _ = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    w = walk(bin_path, item.mob_id)
    tc = lambda n: frames_to_tc(w["tc_start"] + n, nominal, bool(w.get("tc_drop")))
    tr = load_transcripts(name)
    ivmap = _interview_map(root, tr)
    spans = cut_interview_spans(bin_path, w, ivmap, fps)
    findings, flags_out = [], []
    # 1 flags
    for f in legal.get("flags") or []:
        label, query, who = flag_spec(f, cast)
        row = {"flag": label, "query": query, "who": who, "in_cut": [], "not_in_cut": []}
        if not query:
            row["note"] = "no search terms: add `terms:` to this flag in the bible"
        else:
            alts = _terms(query)
            hits = [(iv, s["t_start"], s["t_end"], s["text"]) for iv, segs in tr.items() if _cast_match(who, iv, b)
                    for s in segs if _hit(s["text"], alts)]      # interviewer lines count too: legal hears everything
            inn, out = locate(hits, spans, fps)
            row["in_cut"] = [{**x, "tc": tc(x["rec"]), "source_tc": _hms(x["t"])} for x in sorted(inn, key=lambda x: x["rec"])]
            row["not_in_cut"] = [{**x, "source_tc": _hms(x["t"])} for x in out][:10]
            for x in row["in_cut"]:
                findings.append({"severity": "warn", "rule": "legal_flag_in_cut", "at": x["tc"],
                                 "message": f"{label}: {x['interview']} @ {x['source_tc']} \"{x['text'][:90]}\""})
        flags_out.append(row)
    # 2 releases: who the cut shows/plays
    agg = per_source(w, nominal)
    seen_cast = {}
    for mid, a in agg.items():
        nm = (w["sources"].get(mid) or {}).get("name") or ""
        for c in cast:
            keys = [str(c.get("code", ""))] + [str(x) for x in c.get("aliases") or []] + [str(c.get("name", "")).replace(" ", "_")]
            if any(k and len(k) >= 4 and k.lower() in nm.lower() for k in keys):
                r = seen_cast.setdefault(c.get("name"), {"name": c.get("name"), "release": c.get("release") or "UNKNOWN",
                                                         "first_tc": tc(a["first_rec"]), "clips": 0})
                r["clips"] += 1
                break
    for r in seen_cast.values():
        if str(r["release"]).upper() != "RELEASED":
            findings.append({"severity": "error", "rule": "release_missing", "at": r["first_tc"],
                             "message": f"{r['name']} is in the cut; release = {r['release']}"})
    # 3 third-party footage (pictures only)
    third_dirs = [t.lower() for t in (legal.get("third_party_dirs") or THIRD_DIRS)]
    footage = []
    for mid, a in sorted(agg.items(), key=lambda kv: kv[1]["first_rec"]):
        if not any(t.startswith("V") for t in a["tracks"]):
            continue
        src = w["sources"].get(mid) or {}
        orig = (source_files(src) or [""])[0]
        folders = [d.lower() for d in os.path.dirname(orig).split(os.sep)]
        why = next((d for d in folders for t in third_dirs if t in d), None)
        if not why and DOWNLOADER.search(os.path.basename(orig) or src.get("name") or ""):
            why = "downloaded (name pattern)"
        if why:
            owner = next((c.get("name") for c in cast if any(k and len(str(k)) >= 4 and str(k).lower() in (src.get("name") or "").lower()
                                                               for k in [c.get("code")] + list(c.get("aliases") or []))), "")
            footage.append({"clip": src.get("name"), "first_tc": tc(a["first_rec"]), "seconds": round(a["frames"] / fps, 1),
                            "uses": a["uses"], "origin": why, "cast_owner": owner, "file": os.path.basename(orig)})
    # 3b bleeps: tone clips in the cut (a 1 kHz tone mid-cut is a bleep)
    from .turnover import TONE
    bleeps = sorted({tc(u["rec"]) for u in w["uses"] if TONE.match((w["sources"].get(u["mob"]) or {}).get("name") or "")})
    for x in bleeps:
        findings.append({"severity": "info", "rule": "bleep", "at": x, "message": "tone clip (bleep): check what it covers"})
    # 4 music (from the cue sheet engine, no files written)
    from .cuesheet import cue_sheet
    cs = cue_sheet(project, sequence, write_file=False)
    music = [{"cue": c["cue"], "title": c["title"], "artist": c["artist"], "in": c["in"], "duration": c["duration"],
              "explicit": c["explicit"], "commercial": bool(c["artist"])} for c in cs["cues"]]
    for m in music:
        if m["explicit"]:
            findings.append({"severity": "warn", "rule": "explicit_music", "at": m["in"], "message": f"cue {m['cue']} {m['title']}: explicit version"})
    n_comm = sum(1 for m in music if m["commercial"])
    status = (b.get("show") or {}).get("status")
    md = [f"# Legal log: {item.name}", "", f"{name} · TRT {frames_to_tc(w['length'], nominal)} · "
          f"{len(spans)} interview segments mapped to transcripts", ""]
    if str(status).lower() == "wrapped" or "not for air" in str(b.get("legal", "")).lower():
        md += ["_Show status: " + str(status) + ". Listed for completeness._", ""]
    md += ["## Flags (bible), located in the cut"]
    for r in flags_out:
        md.append(f"- **{r['flag']}** (`{r['query'] or '—'}`{', ' + r['who'] if r['who'] else ''}): "
                  f"{len(r['in_cut'])} in the cut, {len(r['not_in_cut'])} only in the transcripts" + (f" — {r['note']}" if r.get("note") else ""))
        md += [f"  - `{x['tc']}` {x['interview']} @ {x['source_tc']}: “{x['text'][:110]}”" for x in r["in_cut"][:8]]
    md += ["", "## Cast releases", "| cast | release | first seen | clips |", "|---|---|---|---|"]
    md += [f"| {r['name']} | {r['release']} | {r['first_tc']} | {r['clips']} |" for r in sorted(seen_cast.values(), key=lambda r: r["first_tc"])]
    md += ["", f"## Third-party footage ({len(footage)} clips, {round(sum(f['seconds'] for f in footage))} s)",
           "| first TC | clip | s | origin | cast owner |", "|---|---|---|---|---|"]
    md += [f"| {f['first_tc']} | {f['clip'][:60]} | {f['seconds']} | {f['origin']} | {f['cast_owner']} |" for f in footage[:120]]
    md += ["", f"## Bleeps ({len(bleeps)})"] + [f"- `{x}` tone" for x in bleeps]
    md += ["", f"## Music ({len(music)} cues; {n_comm} name a commercial artist)",
           "| cue | in | title | artist | dur | explicit |", "|---|---|---|---|---|---|"]
    md += [f"| {m['cue']} | {m['in']} | {m['title']} | {m['artist']} | {m['duration']} | {m['explicit']} |" for m in music]
    md += ["", "_Locators are not read yet: save the bin (Cmd-S) and run with Avid open for marker-based flags (next build)._",
           f"_Binrunner legal_log · read-only · {round(time.time() - t0, 1)} s_"]
    text = "\n".join(md)
    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{dt.datetime.now():%y%m%d-%H%M}_legal_{item.name[:60]}.md".replace("/", "_"))
        open(path, "w", encoding="utf-8").write(text + "\n")
    out = {"project": name, "sequence": item.name, "flags": flags_out, "cast": list(seen_cast.values()), "third_party": footage,
           "music": music, "bleeps": bleeps, "findings": findings, "interview_segments_mapped": len(spans), "report_file": path,
           "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "legal_log", name, t0, not any(f["severity"] == "error" for f in findings),
                  f"{sum(len(r['in_cut']) for r in flags_out)} flagged lines in cut, {len(footage)} third-party clips", {})
    return out
