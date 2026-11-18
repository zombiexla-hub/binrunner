"""transcript_tracker: where every interview stands on the way to a transcript (Phase 1 duty, R0).

One row per interview. Two generations of the same interview (Name_Interview + Name_Interview.new.01,
linked master + managed transcode) count as ONE interview.
Stages:
  captured     the clip is in the interviews bin; media online/offline from the usual media audit
  transcribed  a transcript exists on local disk (Marker Studio .md / .timing.jsonl / markers .txt, or
               any text file carrying the clip's name under bible transcripts.dirs), or Marker Studio's
               DB has a row whose group_name is the clip
  late         no transcript anywhere and the clip is older than the SLA (default 24 h)
Lamp TRANSCRIPTS: LIT when anything is late.

Avid's own transcripts (GetTranscriptInfo) are NOT a source: on the editor's MC 26.8 the call answers
"Not supported by current model of MC" (ErrorType 95, 2026-11-02) - the transcription feature is not in
this license tier. Marker Studio is the house transcription path.

Bible (optional, all keys have defaults):
  transcripts:
    bin: INTERVIEWS                       # bin holding the interviews (substring match like other tools)
    dirs: ["~/Movies/Binrunner Transcripts"]   # LOCAL folders searched recursively for transcript files
    db: null                              # optional transcription log DB (setting transcripts_db)
    sla_hours: 24
    generation_suffixes: ['\\.new\\.\\d+$']   # strip these to merge generations of one interview
    interview_pattern: null               # regex; default = bible naming.interview, else every video clip
"""
import datetime as dt
import os, re, shutil, sqlite3, subprocess, tempfile, time

from . import bible as biblemod, project as proj, store, tools
from . import config
from .paths import is_denied

DEFAULTS = {
    "bin": "INTERVIEWS",
    "dirs": [config.setting("transcripts", "~/Movies/Binrunner Transcripts")],
    "db": config.setting("transcripts_db"),
    "sla_hours": 24,
    "generation_suffixes": [r"\.new\.\d+$"],
    "interview_pattern": None,
}
TEXT_EXT = {".md", ".jsonl", ".txt", ".srt", ".vtt", ".json", ".docx", ".csv"}
MAX_FILES = 50000


def slug(s):
    """Marker Studio's file-name style: '0528 FINAL ALL CAST DINNER.Grp.01' -> '0528-final-all-cast-dinner-grp-01'."""
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", (s or "").lower())).strip("-")


def base_name(name, suffixes):
    b = name
    for sfx in suffixes:
        b = re.sub(sfx, "", b)
    return b


def _config(project_name):
    try:
        b = biblemod.load(project_name) or {}
    except Exception:
        b = {}
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in (b.get("transcripts") or {}).items() if v is not None})
    if not cfg.get("interview_pattern"):
        cfg["interview_pattern"] = ((b.get("naming") or {}).get("interview")) or None
    cfg["dirs"] = [os.path.expanduser(d) for d in (cfg["dirs"] or [])]
    return cfg


def scan_dirs(dirs):
    """Local text-ish files under the configured folders: (path, stem_lower, stem_slug, mtime)."""
    files, notes = [], []
    for d in dirs:
        if is_denied(d):
            notes.append(f"transcripts dir skipped (not a local path Binrunner may read): {d}")
            continue
        if not os.path.isdir(d):
            notes.append(f"transcripts dir missing: {d}")
            continue
        n0 = len(files)
        for root, dnames, fnames in os.walk(d):
            dnames[:] = [x for x in dnames if not x.startswith(".")]
            for fn in fnames:
                if fn.startswith(".") or os.path.splitext(fn)[1].lower() not in TEXT_EXT:
                    continue
                p = os.path.join(root, fn)
                stem = fn
                for ext in (".timing.jsonl", ".jsonl", ".md", ".txt", ".srt", ".vtt", ".json", ".docx", ".csv"):
                    if stem.lower().endswith(ext):
                        stem = stem[: -len(ext)]
                        break
                try:
                    mt = os.path.getmtime(p)
                except OSError:
                    continue
                files.append((p, stem.lower(), slug(stem), mt))
                if len(files) >= MAX_FILES:
                    notes.append(f"stopped scanning at {MAX_FILES} files")
                    return files, notes
        notes.append(f"scanned {d}: {len(files) - n0} text files")
    return files, notes


def read_db(db_path):
    """Marker Studio's transcripts table, read from a private temp copy (never the live file)."""
    if not db_path:
        return [], "no Marker Studio DB configured"
    if not os.path.exists(db_path):
        return [], f"Marker Studio DB missing: {db_path}"
    tmp = tempfile.mkdtemp(prefix="br_msdb_")
    cp = os.path.join(tmp, "marker_studio.db")
    try:
        # cp in a subprocess with a timeout: a stalled SMB mount must not hang the tracker
        subprocess.run(["cp", db_path, cp], check=True, timeout=20)
        con = sqlite3.connect(cp)
        rows = con.execute("SELECT group_name, created_at, session_date, fps, marker_count, transcript_path, "
                           "markers_path, script_path FROM transcripts").fetchall()
        con.close()
        return [dict(zip(("group_name", "created_at", "session_date", "fps", "marker_count", "transcript_path",
                          "markers_path", "script_path"), r)) for r in rows], f"Marker Studio DB: {len(rows)} rows"
    except Exception as e:
        return [], f"Marker Studio DB unreadable: {type(e).__name__}: {str(e)[:120]}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def match_files(base, files):
    bl, bs = base.lower(), slug(base)
    hits = [f for f in files if (bl and bl in f[1]) or (bs and len(bs) >= 4 and bs in f[2])]
    hits.sort(key=lambda f: -f[3])
    return hits


def match_db(base, rows, suffixes):
    bl, bs = base.lower(), slug(base)
    out = []
    for r in rows:
        g = base_name(r.get("group_name") or "", suffixes)
        if g.lower() == bl or slug(g) == bs or (bs and len(bs) >= 4 and bs in slug(g)):
            out.append(r)
    return out


def _parse_ts(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s)).timestamp()
    except Exception:
        return None


def transcript_tracker(project, bin_name=None, sla_hours=None):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    cfg = _config(name)
    bin_name = bin_name or cfg["bin"]
    sla = float(sla_hours if sla_hours is not None else cfg["sla_hours"])
    suffixes = cfg["generation_suffixes"]
    rx = re.compile(cfg["interview_pattern"]) if cfg.get("interview_pattern") else None
    notes = []

    r = tools.read_bin(name, bin_name, kinds=["clip"], with_media=False, limit=10000)
    clips = [i for i in r.get("items", []) if i.get("video_tracks")]
    if rx:
        # off-pattern interviews the bible names as a cast alias still count (2026-11-06: PriyaInterview was
        # silently never transcribed because it breaks the Name_Interview pattern)
        aliases = {str(a).lower() for c in (biblemod.load(name) or {}).get("cast") or [] for a in c.get("aliases") or []}
        matched = [i for i in clips if rx.search(base_name(i["name"], suffixes))
                   or base_name(i["name"], suffixes).lower() in aliases]
        skipped = len(clips) - len(matched)
        if matched:
            clips = matched
            if skipped:
                notes.append(f"{skipped} video clip(s) in the bin do not match the interview pattern and were ignored")
        else:
            notes.append("no clip matched the bible interview pattern; tracking every video clip in the bin")
    try:
        mc = tools.media_check(name, bin_name, False, False, 5000)
        offline = {o["name"] for o in mc.get("offline", [])}
    except Exception as e:
        offline, mc = set(), None
        notes.append(f"media audit skipped: {type(e).__name__}")

    files, fnotes = scan_dirs(cfg["dirs"])
    notes += fnotes
    rows, dnote = read_db(cfg.get("db"))
    notes.append(dnote)

    from .paths import now as _now
    now = _now()
    groups = {}
    for c in clips:
        groups.setdefault(base_name(c["name"], suffixes), []).append(c)
    interviews, late, missing = [], [], []
    for base, gen in sorted(groups.items()):
        created = min((_parse_ts(g.get("created")) or now for g in gen), default=None)
        age_h = (now - created) / 3600 if created else None
        fh = match_files(base, files)
        dh = match_db(base, rows, suffixes)
        row = {"interview": base, "generations": [g["name"] for g in gen],
               "created": dt.datetime.fromtimestamp(created).isoformat(timespec="minutes") if created else "",
               "age_hours": round(age_h, 1) if age_h is not None else None,
               "length_frames": max(g.get("length") or 0 for g in gen),
               "online": not any(g["name"] in offline for g in gen),
               "files": [{"path": f[0], "modified": dt.datetime.fromtimestamp(f[3]).isoformat(timespec="minutes")} for f in fh[:6]],
               "db": [{"group_name": d["group_name"], "created_at": d["created_at"], "transcript": d["transcript_path"],
                       "markers": d["marker_count"]} for d in dh[:3]]}
        if fh or dh:
            row["status"] = "transcribed"
        elif age_h is not None and age_h > sla:
            row["status"] = "late"
            late.append(base)
        else:
            row["status"] = "missing"
            missing.append(base)
        interviews.append(row)
    lamp = "LIT" if late else "DARK"
    counts = {"interviews": len(interviews), "transcribed": sum(i["status"] == "transcribed" for i in interviews),
              "missing": len(missing), "late": len(late), "offline": sum(not i["online"] for i in interviews)}
    out = {"project": name, "bin": r.get("bin") or bin_name, "lamp": lamp, "sla_hours": sla, "counts": counts,
           "late": late, "missing": missing, "interviews": interviews,
           "sources": {"dirs": cfg["dirs"], "files_scanned": len(files), "db": cfg.get("db"), "db_rows": len(rows),
                       "avid_transcripts": "unavailable on this MC license (GetTranscriptInfo: not supported)"},
           "notes": notes, "seconds": round(time.time() - t0, 1)}
    con = store.connect()
    store.log_run(con, "transcript_tracker", name, t0, lamp == "DARK",
                  f"lamp {lamp}: {counts['transcribed']}/{counts['interviews']} transcribed, {counts['late']} late",
                  {k: out[k] for k in ("lamp", "counts", "late", "missing")})
    return out
