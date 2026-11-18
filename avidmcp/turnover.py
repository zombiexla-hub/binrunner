"""turnover_sound (Phase 3, R0 report; the AAF export is a later G1 step): is this cut ready to hand to the mixer?

Per audio track: its lane (from the track's own name in Avid, else the house layout in the bible), what actually
sits on it (dialogue / music / sfx, by where each clip's original file lives), format, mute/solo.
  warn  a clip on the wrong lane (music on a dialogue track, sfx on a music track...), with first TC
  warn  muted or soloed tracks (the mixer gets what the AAF holds, not what the editor hears)
  warn  an unnamed track that carries clips
  info  format differs from the house layout (only when the bible applies the house map)
  info  named tracks that are empty
"""
import datetime as dt, os, re, time

from . import bible as biblemod, project as proj, store
from .cutwalk import walk, source_files, track_info
from .cuesheet import classify, _cfg, VIDEO_EXT
from .output import find_sequence, fps_of, frames_to_tc

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
TONE = re.compile(r"^TONE\b|\bbleep\b|^BEEP\b", re.I)
LANE_WORDS = [("aux", r"reverb|option|alt\b|guide|scratch|temp vo|bleep"),
              ("dialogue", r"intv|interview|bites?|dialog|\bdx\b|sync|\bnat|\bvo\b|voice"),
              ("sfx", r"sfx|\bfx\b|effects|sound design"),
              ("music", r"music|\bmx\b|score|song")]


def lane_of(name):
    n = (name or "").lower()
    for lane, rx in LANE_WORDS:
        if re.search(rx, n):
            return lane
    return ""


def _expand(spec):
    """{'A1-A8': {...}, 'A9': {...}} -> {'A1': {...}, ...}; a non-dict spec (prose) -> {}."""
    out = {}
    if not isinstance(spec, dict):
        return out
    for k, v in spec.items():
        m = re.fullmatch(r"A(\d+)(?:-A?(\d+))?", str(k).strip())
        if m and isinstance(v, dict):
            for i in range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1):
                out[f"A{i}"] = v
    return out


def check_tracks(tinfo, uses, kind_of, house, nominal, tc0=0):
    """Pure core. kind_of: mob -> 'dialogue'|'music'|'sfx'. house: label -> {use, format}."""
    rows, findings = [], []
    labels = sorted((l for l in tinfo if l.startswith("A")), key=lambda l: int(l[1:]))
    for lab in labels:
        t = tinfo[lab]
        lane = lane_of(t["name"]) or (house.get(lab) or {}).get("use", "")
        segs = [u for u in uses if u["track"] == lab]
        mix = {}
        for u in segs:
            k = kind_of.get(u["mob"], "dialogue")
            mix.setdefault(k, []).append(u)
        row = {"track": lab, "name": t["name"], "lane": lane or "?", "format": t["format"], "mute": t["mute"], "solo": t["solo"],
               "segments": len(segs), "content": {k: len(v) for k, v in mix.items()}}
        rows.append(row)
        f = lambda sev, rule, msg, at=None: findings.append({"severity": sev, "rule": rule, "track": lab, "at": at, "message": msg})
        if t["mute"] and segs:
            f("warn", "track_muted", f"{lab} '{t['name']}' is muted with {len(segs)} clips on it: the AAF still carries them")
        if t["solo"]:
            f("warn", "track_solo", f"{lab} '{t['name']}' is soloed")
        if segs and not t["name"] and not house.get(lab):
            f("warn", "track_unnamed", f"{lab} carries {len(segs)} clips ({', '.join(mix)}) but has no name")
        if not segs and t["name"]:
            f("info", "track_empty", f"{lab} '{t['name']}' is empty")
        if "tone" in mix:
            us = mix["tone"]
            f("info", "tone", f"{len(us)} tone clip(s) on {lab} (bleep?) first at {frames_to_tc(tc0 + min(u['rec'] for u in us), nominal)}",
              frames_to_tc(tc0 + min(u["rec"] for u in us), nominal))
        if lane in ("dialogue", "music", "sfx"):
            for k, us in mix.items():
                if k != lane and k != "tone":
                    first = min(u["rec"] for u in us)
                    f("warn", "wrong_lane", f"{len(us)} {k} clip(s) on {lane} track {lab} '{t['name'] or lane}'",
                      frames_to_tc(tc0 + first, nominal))
        hf = (house.get(lab) or {}).get("format")
        if hf and t["format"] and hf != t["format"]:
            f("info", "format", f"{lab} is {t['format']}; the house layout says {hf}")
    return rows, findings


def sound_analysis(name, bin_path, mob_id):
    """What sits on each audio track of one sequence: tinfo, uses, kind_of (mob -> dialogue/music/sfx/tone), house map.
    Reads bin files only (works on a closed bin or a scratch copy)."""
    b = biblemod.load(name) or {}
    w = walk(bin_path, mob_id)
    tinfo = track_info(bin_path, mob_id)
    mdirs, sdirs, _skip = _cfg(name)
    on_video = {u["mob"] for u in w["uses"] if u["track"].startswith("V")}
    music_lanes = {lab for lab, t in tinfo.items() if lab.startswith("A") and lane_of(t["name"]) == "music"}
    used_on = {}
    for u in w["uses"]:
        if u["track"].startswith("A"):
            used_on.setdefault(u["mob"], set()).add(u["track"])
    kind_of = {}
    for mid, s in w["sources"].items():
        if TONE.match(s.get("name") or ""):
            kind_of[mid] = "tone"
            continue
        p = (source_files(s) or [""])[0]
        k = classify(p, s.get("name"), mdirs, sdirs)
        is_video = mid in on_video or os.path.splitext(p)[1].lower() in VIDEO_EXT
        if k and is_video:
            k = None
        # a video file's sound cut ONLY onto music tracks is the editor using it as music (the editor 11-12), not dialogue
        if not k and is_video and used_on.get(mid) and used_on[mid] <= music_lanes:
            k = "music"
        kind_of[mid] = k or "dialogue"
    own = ((biblemod.load(name, resolve=False) or {}).get("tracks") or {}).get("audio")
    # a show bible that describes its tracks in prose opts out of the house map (the pilot show: 'no fixed map')
    house = {} if (own is not None and not _expand(own)) else _expand(((b.get("tracks") or {}).get("audio")))
    return {"walk": w, "tinfo": tinfo, "kind_of": kind_of, "house": house}


def turnover_sound(project, sequence=None, write_file=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    b = biblemod.load(name) or {}
    bin_path, item, _ = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    a = sound_analysis(name, bin_path, item.mob_id)
    w, tinfo, kind_of, house = a["walk"], a["tinfo"], a["kind_of"], a["house"]
    rows, findings = check_tracks(tinfo, w["uses"], kind_of, house, nominal, w["tc_start"])
    findings.sort(key=lambda f: ({"error": 0, "warn": 1, "info": 2}[f["severity"]], int(f["track"][1:])))
    ready = not any(f["severity"] in ("error", "warn") for f in findings)
    md = [f"# Sound turnover check: {item.name}", "",
          f"{name} · TRT {frames_to_tc(w['length'], nominal)} · {len(rows)} audio tracks · "
          f"**{'READY' if ready else 'FIX BEFORE TURNOVER'}**",
          "" if house else "_No house track map applies to this show (bible `tracks.audio` is a description); lanes come from Avid track names._", "",
          "| track | name | lane | format | clips | content | mute/solo |", "|---|---|---|---|---|---|---|"]
    md += [f"| {r['track']} | {r['name']} | {r['lane']} | {r['format']} | {r['segments']} | "
           f"{', '.join(f'{k} {v}' for k, v in r['content'].items())} | {'M' if r['mute'] else ''}{'S' if r['solo'] else ''} |" for r in rows]
    for sev, title in (("warn", "Fix"), ("info", "FYI")):
        fs = [f for f in findings if f["severity"] == sev]
        if fs:
            md += ["", f"## {title}"] + [f"- {('`' + f['at'] + '` ') if f['at'] else ''}{f['message']}" for f in fs]
    md += ["", "Next step (needs Avid open, not built yet): AAF export of the audio tracks + a reference QuickTime with "
           "TC burn (`output profile=preview`).", f"_Binrunner turnover_sound · read-only · {round(time.time() - t0, 1)} s_"]
    text = "\n".join(md)
    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{dt.datetime.now():%y%m%d-%H%M}_turnover_sound_{item.name[:60]}.md".replace("/", "_"))
        open(path, "w", encoding="utf-8").write(text + "\n")
    out = {"project": name, "sequence": item.name, "ready": ready, "tracks": rows, "findings": findings,
           "report_file": path, "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "turnover_sound", name, t0, ready, f"{len(findings)} findings", {})
    return out
