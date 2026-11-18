"""cue_sheet (Phase 3, R1): the music cue sheet an AE hands to the music supervisor / network.

One row per cue = one continuous use of one song. Original and instrumental versions of the same song
(the editor's original+instrumental pairs) merge into one cue when they touch; usage is BV if any vocal version
plays, BI if only instrumentals. Gaps <= gap_seconds join; a later reuse is a new cue.
Music vs SFX comes from where the ORIGINAL file lives (bible `cue_sheet.music_dirs` / `sfx_dirs`, folder-name
tokens, case-insensitive). Composer / publisher / PRO stay blank: no file carries them reliably.
Reads a private bin copy; writes CSV + Markdown to ~/.binrunner/reports/<project>/ only.
"""
import csv, datetime as dt, os, re, time

from . import bible as biblemod, project as proj, store
from .cutwalk import walk, source_files, nfc, track_info
from .output import find_sequence, fps_of, frames_to_tc

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
MUSIC_DIRS = ["music", "audio48k"]
SFX_DIRS = ["sfx", "sound effects"]
SKIP_TRACKS = ["reverb", "option", "alt", "guide", "scratch"]     # track names that are not a use of their own
INSTR = re.compile(r"instrumental|karaoke|backing track|no vocals?", re.I)
YT_TAIL = re.compile(r"_[A-Za-z0-9_-]{11}(_audio48k)?$|_audio48k$")
NEW = re.compile(r"(\.\w{2,4})?\.new\.\d+$")
VIDEO_EXT = (".mov", ".mp4", ".m4v", ".mxf", ".mkv", ".webm", ".avi", ".mts")
QUAL = re.compile(r"\s*[\(\[][^\)\]]*(prod\.?|lyric|official|video|audio|explicit|clean|remaster|visuali[sz]er|feat\.?|ft\.)[^\)\]]*[\)\]]", re.I)
EXPLICIT = re.compile(r"\bexplicit\b", re.I)


def _cfg(name):
    c = (biblemod.load(name) or {}).get("cue_sheet") or {}
    return ([t.lower() for t in c.get("music_dirs") or MUSIC_DIRS], [t.lower() for t in c.get("sfx_dirs") or SFX_DIRS],
            [t.lower() for t in c.get("skip_track_names") or SKIP_TRACKS])


def classify(path, clip_name, music_dirs=MUSIC_DIRS, sfx_dirs=SFX_DIRS):
    """'music' | 'sfx' | None, from the original file's folders (then the clip name for tones)."""
    if re.match(r"^TONE\b", clip_name or "", re.I):
        return None
    folders = [d.lower() for d in os.path.dirname(path or "").split(os.sep) if d]
    if any(t in d for d in folders for t in sfx_dirs):
        return "sfx"
    if any(t in d for d in folders for t in music_dirs):
        return "music"
    return None


def parse_title(path, clip_name=""):
    a, t, v, k, _ = parse_title_x(path, clip_name)
    return a, t, v, k


def parse_title_x(path, clip_name=""):
    """-> (artist, title, version, song_key). 'Ana Rio - Blue Line (Instrumental).m4a' ->
    ('Ana Rio', 'Blue Line', 'Instrumental', 'blue line'); '07 - Blue Line.mp3' -> ('', 'Blue Line', 'Original', ...);
    'Nova_VBmMU_iwe6U_audio48k.wav' -> ('', 'Nova', 'Original', 'nova')."""
    base = nfc(os.path.splitext(os.path.basename(path))[0]) if path else NEW.sub("", clip_name or "")
    base = re.sub(r"\s*\(\d{1,2}\)$", "", base)     # browser duplicate-download suffix: 'Song (1)'
    version = "Instrumental" if INSTR.search(base) else "Original"
    t = re.sub(r"[\(\[「【]\s*(official\s+)?(instrumental|karaoke)[^\)\]」】]*[\)\]」】]", " ", base, flags=re.I)
    t = YT_TAIL.sub("", t)
    t = re.sub(r"\s*\b\d+$", "", t) if re.search(r"」|\)", base) else t      # 'Song「Instrumental」- Artist 4'
    t = t.replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip(" -")
    artist = ""
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+|\s*[-–—]\s+(?=[A-Z])", t) if p.strip()]
    if len(parts) >= 2:
        if re.fullmatch(r"\d{1,3}", parts[0]):        # track number
            parts = parts[1:]
        if len(parts) >= 2:
            # 'Artist - Title' is the norm; 'Title - Artist' when the artist part is a known-name tail ('- Mila Stone')
            if "「" in base or "」" in base:
                t, artist = parts[0], parts[-1]
            else:
                artist, t = parts[0], " - ".join(parts[1:])
        else:
            t = parts[0]
    explicit = bool(EXPLICIT.search(base))
    t = QUAL.sub("", t).strip(" -")
    stripped = re.sub(r"\b(official\s+)?(instrumental|karaoke)\b.*$", "", t, flags=re.I).strip(" -")
    if not stripped and artist:              # 'Singalong - Official Karaoke': the channel is all we know
        stripped, artist = artist, ""
    t = stripped or t
    key = re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
    return artist, t, version, key, explicit


def _union(spans):
    """Total frames covered by [(a, z)] spans, overlaps counted once."""
    total, end = 0, None
    for a, z in sorted(spans):
        if end is None or a > end:
            total += z - a
            end = z
        elif z > end:
            total += z - end
            end = z
    return total


def build_cues(uses, sources, kinds, fps, gap_seconds=1.0, registry=None):
    """uses: walk()['uses']; kinds: mob -> ('music'|'sfx', path). Returns (cues, sfx rows)."""
    gap = int(round(gap_seconds * fps))
    music, sfx = [], {}
    for u in uses:
        k = kinds.get(u["mob"])
        if not k:
            continue
        kind, path = k
        name = (sources.get(u["mob"]) or {}).get("name") or ""
        if kind == "sfx":
            r = sfx.setdefault(os.path.basename(path) or name, {"file": os.path.basename(path) or name, "uses": 0, "frames": 0, "tracks": []})
            r["uses"] += 1; r["frames"] += u["len"]
            if u["track"] not in r["tracks"]:
                r["tracks"].append(u["track"])
            continue
        artist, title, version, key, explicit = parse_title_x(path, name)
        e = (registry or {}).get(nfc(os.path.basename(path)))
        src = "file name"
        if e and e.get("title"):          # the registry is the source of truth (the editor 11-16); clip/file names are not
            title, artist = e["title"], e.get("artist") or ""
            version, explicit = e.get("version") or version, bool(e.get("explicit"))
            import unicodedata              # one song = one key: title only, accents folded (artist spellings vary)
            key = re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()).strip()
            src = "confirmed" if e.get("status") == "confirmed" else (
                "file name" if (e.get("basis") or "").startswith("file name") else "proposed")
        music.append({"key": key, "a": u["rec"], "z": u["rec"] + u["len"], "track": u["track"], "artist": artist,
                      "title": title, "version": version, "file": os.path.basename(path), "explicit": explicit,
                      "src": src, "reg": e or {}})
    music.sort(key=lambda m: (m["key"], m["a"]))
    cues = []
    for m in music:
        c = cues[-1] if cues and cues[-1]["key"] == m["key"] and m["a"] <= cues[-1]["z"] + gap else None
        if c is None:
            c = {"key": m["key"], "a": m["a"], "z": m["z"], "tracks": [], "versions": [], "files": [], "artist": m["artist"],
                 "title": m["title"], "explicit": False, "srcs": [], "reg": {}, "spans": []}
            cues.append(c)
        c["z"] = max(c["z"], m["z"])
        c["spans"].append((m["version"], m["a"], m["z"]))
        c["explicit"] = c["explicit"] or m["explicit"]
        if len(m["title"]) < len(c["title"]):          # shortest clean title wins ('Not In Town' over '... Official')
            c["title"] = m["title"]
        c["artist"] = c["artist"] or m["artist"]
        if m["src"] not in c["srcs"]:
            c["srcs"].append(m["src"])
        for fld in ("composer", "publisher", "pro", "licence"):
            if m["reg"].get(fld) and not c["reg"].get(fld):
                c["reg"][fld] = m["reg"][fld]
        for fld, v in (("tracks", m["track"]), ("versions", m["version"]), ("files", m["file"])):
            if v not in c[fld]:
                c[fld].append(v)
    cues.sort(key=lambda c: c["a"])
    for i, c in enumerate(cues, 1):
        c["cue"] = i
        c["usage"] = "BV" if "Original" in c["versions"] else "BI"
        # the editor 11-16: a cue that uses both versions says how much of each, not just 'Original + Instrumental'
        per = {v: _union([(a, z) for vv, a, z in c["spans"] if vv == v]) for v in c["versions"]}
        order = sorted(per, key=lambda v: (v != "Original", v))
        c["version_text"] = order[0] if len(order) == 1 else " / ".join(f"{v} {mmss(per[v], fps)}" for v in order)
    # one line per RECORDING (file): who clears masters needs the file, not the song (the editor 11-16)
    recs = {}
    for m in music:
        r = recs.setdefault(m["file"], {"file": m["file"], "title": m["title"], "artist": m["artist"], "version": m["version"],
                                        "uses": 0, "spans": [], "source": m["reg"].get("source", ""),
                                        "title_source": m["src"]})
        r["uses"] += 1
        r["spans"].append((m["a"], m["z"]))
    recordings = []
    for r in recs.values():
        r["frames"] = _union(r.pop("spans"))
        recordings.append(r)
    recordings.sort(key=lambda r: (r["title"].lower(), r["version"] != "Original", r["file"].lower()))
    build_cues.recordings = recordings
    return cues, sorted(sfx.values(), key=lambda r: -r["uses"])


def mmss(frames, fps):
    s = int(round(frames / fps))
    return f"{s // 60}:{s % 60:02d}"


def _who():
    """'Full Name (user) on host': the macOS account Binrunner runs as."""
    import getpass, pwd, socket
    u = getpass.getuser()
    try:
        full = (pwd.getpwnam(u).pw_gecos or "").split(",")[0].strip()
    except KeyError:
        full = ""
    host = ""
    try:
        import subprocess
        host = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        pass
    host = host or re.sub(r"\.(lan|local)$", "", socket.gethostname())
    return f"Binrunner for {full or u} ({u}) on {host}"


def provenance(name, bin_path, item, export=None):
    """Header facts every cue sheet carries: what sequence, where it lives, when/who exported it.
    export (optional): {'at': datetime|str, 'by': str, 'file': path, 'composition': name inside the AAF}."""
    e = export or {}
    at = e.get("at")
    at = at.strftime("%Y-%m-%d %H:%M %Z").strip() if hasattr(at, "strftime") else (at or "")
    return [("sequence", item.name), ("project", name), ("bin", os.path.splitext(os.path.basename(bin_path))[0]),
            ("sequence modified", item.last_modified.strftime("%Y-%m-%d %H:%M") if getattr(item, "last_modified", None) else ""),
            ("exported", at or "not exported (report only)"), ("exported by", e.get("by") or _who()),
            ("export file", os.path.basename(e["file"]) if e.get("file") else ""),
            ("name inside the AAF", e.get("composition") or ""),
            ("sheet built", dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"))]


def cue_sheet(project, sequence=None, gap_seconds=1.0, write_file=True, export=None):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    bin_path, item, _ = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    w = walk(bin_path, item.mob_id)
    mdirs, sdirs, skip = _cfg(name)
    tinfo = track_info(bin_path, item.mob_id)
    skipped = {lab: t["name"] for lab, t in tinfo.items() if lab.startswith("A") and t["name"]
               and any(k in t["name"].lower() for k in skip)}
    muted = {lab for lab, t in tinfo.items() if t["mute"]}
    uses = [u for u in w["uses"] if u["track"] not in skipped and u["track"] not in muted and not u.get("muted")]
    from .turnover import lane_of
    music_lanes = {lab for lab, t in tinfo.items() if lab.startswith("A") and lane_of(t["name"]) == "music"}
    used_on = {}
    for u in uses:
        if u["track"].startswith("A"):
            used_on.setdefault(u["mob"], set()).add(u["track"])
    kinds, on_video, misfiled, from_video = {}, {u["mob"] for u in w["uses"] if u["track"].startswith("V")}, [], []
    for mid, s in w["sources"].items():
        p = (source_files(s) or [""])[0]
        k = classify(p, s.get("name"), mdirs, sdirs)
        is_video = mid in on_video or os.path.splitext(p)[1].lower() in VIDEO_EXT
        if k and is_video:
            if k == "music" and os.path.basename(p) not in misfiled:
                misfiled.append(os.path.basename(p))      # a picture clip filed in a music folder: dialogue, not a cue
            k = None
        # a video file's sound cut ONLY onto music tracks is being used as music (the editor 11-12): it is a cue
        if not k and is_video and used_on.get(mid) and used_on[mid] <= music_lanes:
            k = "music"
            from_video.append(os.path.basename(p))
        if k:
            kinds[mid] = (k, p)
    from . import musicreg
    cues, sfx = build_cues(uses, w["sources"], kinds, fps, gap_seconds, registry=musicreg.load())
    tc0 = w["tc_start"]
    tc = lambda n: frames_to_tc(tc0 + n, nominal, bool(w.get("tc_drop")))
    recordings = [{**r, "duration": mmss(r["frames"], fps)} for r in getattr(build_cues, "recordings", [])]
    rows = [{"cue": c["cue"], "title": c["title"], "artist": c["artist"], "version": c["version_text"],
             "usage": c["usage"], "in": tc(c["a"]), "out": tc(c["z"]), "duration": mmss(c["z"] - c["a"], fps),
             "frames": c["z"] - c["a"], "tracks": " ".join(c["tracks"]), "explicit": "yes" if c["explicit"] else "",
             "source_files": " | ".join(c["files"]),
             "composer": c["reg"].get("composer", ""), "publisher": c["reg"].get("publisher", ""), "pro": c["reg"].get("pro", ""),
             "licence": c["reg"].get("licence", ""),
             "title_source": "file name" if "file name" in c["srcs"] else ("proposed" if "proposed" in c["srcs"] else "confirmed")}
            for c in cues]
    total = sum(r["frames"] for r in rows)
    notes = []
    if skipped:
        notes.append("left off (track names): " + ", ".join(f"{k} '{v}'" for k, v in sorted(skipped.items())))
    if muted:
        notes.append("muted tracks left off: " + ", ".join(sorted(muted)))
    full = [r for r in rows if r["frames"] >= 0.9 * max(w["length"], 1)]
    for r in full:
        notes.append(f"cue {r['cue']} ({r['title']}) runs {r['duration']} on {r['tracks']}, about the whole TRT: confirm by ear it is "
                     "audible (a muted safety bed would be off the sheet)")
    if misfiled:
        notes.append(f"picture clips filed in a music folder, left off: {', '.join(misfiled[:5])}")
    if any(r["explicit"] for r in rows):
        notes.append("explicit versions in the cut: " + ", ".join(f"cue {r['cue']}" for r in rows if r["explicit"]))
    if any(r["usage"] == "BV" for r in rows):
        notes.append("BV = a version without 'instrumental/karaoke' in its name plays; check by ear if a library cue is vocal.")
    if from_video:
        notes.append("sound from video files cut onto music tracks, counted as cues (check the rights of the music in them): "
                     + ", ".join(sorted(set(from_video))[:5]))
    by = {k: sum(1 for r in rows if r["title_source"] == k) for k in ("confirmed", "proposed", "file name")}
    if by["proposed"] or by["file name"]:
        notes.append(f"titles: {by['confirmed']} confirmed, {by['proposed']} proposed (?), {by['file name']} from the file name (!). "
                     "Proposed = looked up, not verified; file-name titles are not reliable. Fix with music_registry.")
    prov = provenance(name, bin_path, item, export)
    md = [f"# Music cue sheet: {item.name}", "", "| | |", "|---|---|"] + [f"| {k} | {v} |" for k, v in prov if v] + ["",
          f"{name} · TRT {frames_to_tc(w['length'], nominal)} · {len(rows)} cues · music {mmss(total, fps)} "
          f"(sum of cue durations) · {fps:g} fps", "",
          "| # | Title | Artist | Version | Use | In | Out | Dur | Tracks | Explicit |", "|---|---|---|---|---|---|---|---|---|---|"]
    mark = {"confirmed": "", "proposed": " ?", "file name": " !"}
    esc = lambda x: str(x).replace("|", "/")
    md += [f"| {r['cue']} | {esc(r['title'])}{mark[r['title_source']]} | {esc(r['artist'])} | {r['version']} | {r['usage']} | {r['in']} | {r['out']} | "
           f"{r['duration']} | {r['tracks']} | {r['explicit']} |" for r in rows]
    if recordings:
        md += ["", f"## Recordings used — {len(recordings)} files (for master clearance: each file is its own recording)",
               "| Song | Artist | Version | Total | Uses | File | Source |", "|---|---|---|---|---|---|---|"]
        md += [f"| {esc(r['title'])}{mark[r['title_source']]} | {esc(r['artist'])} | {r['version']} | {r['duration']} | {r['uses']} | "
               f"{esc(r['file'])} | {r['source'] or '—'} |" for r in recordings]
    if sfx:
        md += ["", f"## SFX (not on the cue sheet) — {len(sfx)} files", "| file | uses | tracks |", "|---|---|---|"]
        md += [f"| {r['file']} | {r['uses']} | {' '.join(r['tracks'])} |" for r in sfx]
    md += ["", "Composer / publisher / PRO are blank: fill from the licence or the library's metadata."] + [f"- {n}" for n in notes]
    md.append(f"\n_Binrunner cue_sheet · read-only · {round(time.time() - t0, 1)} s_")
    text = "\n".join(md)
    files = {}
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        stem = os.path.join(d, f"{dt.datetime.now():%y%m%d-%H%M}_cuesheet_{item.name[:60]}".replace("/", "_"))
        with open(stem + ".csv", "w", newline="", encoding="utf-8") as f:
            # provenance block on top (the editor 11-12: every cue sheet names its sequence, export time and who), then the table
            pw = csv.writer(f)
            for k, v in prov:
                pw.writerow([k, v])
            pw.writerow([])
            wr = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["cue"])
            wr.writeheader(); wr.writerows(rows)
        open(stem + ".md", "w", encoding="utf-8").write(text + "\n")
        files = {"csv": stem + ".csv", "md": stem + ".md"}
        if recordings:
            with open(stem + "_recordings.csv", "w", newline="", encoding="utf-8") as f:
                cols = ["title", "artist", "version", "duration", "frames", "uses", "file", "source", "title_source"]
                wr = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
                wr.writeheader(); wr.writerows(recordings)
            files["recordings_csv"] = stem + "_recordings.csv"
    out = {"project": name, "sequence": item.name, "provenance": dict(prov), "cues": rows, "sfx": sfx, "music_frames": total,
           "recordings": recordings,
           "music_files": sorted({p for k, p in kinds.values() if k == "music" and p}),
           "music_duration": mmss(total, fps), "files": files, "notes": notes, "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "cue_sheet", name, t0, True, f"{len(rows)} cues, {len(sfx)} sfx files", {"cues": len(rows)})
    return out
