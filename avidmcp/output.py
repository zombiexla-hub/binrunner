"""output (Phase 2, Day AE, class R1/G1): a review export of a cut, the way an AE sends one out.

  1. plan (no Avid): which sequence (default = the live cut in CURRENT CUT), a version-named file
     <SEQUENCE>_<STAGE>_<YYMMDD>, a LOCAL output folder, and a preflight of what the cut PLAYS
     (linked files missing or on a network share = the export would fail or crash; 2026-09-18 the pilot show
     export crashed when the NAS dropped mid-export).
  2. apply: export gate (any project, Avid Idle) + one writer at a time -> Avid's own ExportFile with the named
     export setting and "stop if offline media" -> wait until the file stops growing and Avid is Idle
     -> ffprobe: duration must match the sequence length -> an H.264 review copy with a timecode
     window (prep_media.burn_tc, record TC of the sequence) -> distribution log + receipt.

Never overwrites (a taken name gets _v2, _v3 ...). Never writes to the NAS or into the Avid projects
folder. Recipients are recorded in the log; Binrunner sends nothing.
"""
import datetime as dt, hashlib, json, os, re, subprocess, time

from . import binread, bible as biblemod, config, project as proj, paths, store
from .guard import check_export, WriteRefused
from .mobid import api_id, norm_id

OUT_ROOT = os.path.expanduser(config.setting("outputs", "~/Movies/Binrunner Outputs"))
LOG_ROOT = os.path.expanduser("~/.binrunner/outputs")
STAGE_RE = re.compile(r"^[A-Z0-9]{2,12}$")
EXPORTED = re.compile(r"\.Exported\.\d+(_EXPORT)?$")   # Binrunner tags them _EXPORT (the editor 11-13)


class OutputRefused(PermissionError):
    pass


def fps_of(edit_rate):
    """'25' | '25/1' | '30000/1001' -> (float fps, int nominal frames per second for TC math)."""
    s = str(edit_rate or "25").strip()
    if "/" in s:
        a, b = s.split("/", 1)
        f = float(a) / float(b or 1)
    else:
        f = float(s or 25)
    return f, int(round(f))


def ff_rate(fps):
    """The exact rate for ffmpeg's timecode counter: 29.97 -> 30000/1001 (drop frame needs the rational)."""
    for nom in (24, 30, 48, 60, 120):
        if abs(fps - nom * 1000 / 1001) < 0.01:
            return f"{nom * 1000}/1001"
    return str(int(round(fps))) if abs(fps - round(fps)) < 0.01 else f"{fps:.3f}"


def frames_to_tc(n, nominal, drop=False):
    """Frame count -> timecode at the sequence's own rate. Drop frame (29.97/59.94) skips frame numbers
    0-1 (0-3 at 60) at the start of every minute except each tenth, and is written with ';'."""
    n = int(n)
    if drop and nominal in (30, 60):
        d = 2 if nominal == 30 else 4
        per10 = nominal * 600 - 9 * d              # real frames in 10 minutes
        per1 = nominal * 60 - d                    # real frames in a dropped minute
        tens, rem = divmod(n, per10)
        n += 9 * d * tens + (d * ((rem - d) // per1) if rem > d else 0)
        return "%02d:%02d:%02d;%02d" % (n // (3600 * nominal), (n // (60 * nominal)) % 60, (n // nominal) % 60,
                                       n % nominal)
    return "%02d:%02d:%02d:%02d" % (n // (3600 * nominal), (n // (60 * nominal)) % 60, (n // nominal) % 60, n % nominal)


def version_name(sequence, stage, day=None, taken=()):
    """<SEQUENCE>_<STAGE>_<YYMMDD>; a name already used gets _v2, _v3 ... (never overwrite)."""
    if not STAGE_RE.match(stage or ""):
        raise OutputRefused(f"stage {stage!r} must be 2-12 capitals/digits (REVIEW, RC, FC, NETWORK ...)")
    day = day or dt.date.today().strftime("%y%m%d")
    seq = re.sub(r"[^A-Za-z0-9._-]+", "_", sequence).strip("_")
    base = f"{seq}_{stage}_{day}"
    taken = {os.path.splitext(t)[0].lower() for t in taken}
    name, v = base, 1
    while name.lower() in taken or (name + "_TCW").lower() in taken:
        v += 1
        name = f"{base}_v{v}"
    return name


def check_out_dir(path):
    """Local disk only: not the NAS / a network share, not inside the Avid projects folder."""
    p = os.path.normpath(os.path.expanduser(path))
    if paths.is_denied(p) or paths.on_network(p):          # text first: never stat the NAS to refuse it
        raise OutputRefused(f"refused: {path} is on a denied/network volume (an export there can crash Avid)")
    rp = os.path.realpath(p)
    if paths.is_denied(rp) or paths.on_network(rp):
        raise OutputRefused(f"refused: {path} is on a denied/network volume")
    for root in paths.project_roots():
        if paths.inside(rp, root):
            raise OutputRefused(f"refused: {path} is inside the Avid projects folder")
    parts = p.split(os.sep)
    if len(parts) > 2 and parts[1] == "Volumes":            # an external drive: it must be plugged in
        vol = os.sep.join(parts[:3])
        if not os.path.ismount(vol):
            raise OutputRefused(f"refused: {vol} is not mounted, so the export has nowhere to go (setting `outputs`)")
    return p


def _cuts_bins(root, name):
    b = (biblemod.load(name) or {}).get("bins") or {}
    out = []
    for key in ("current_cut_bin", "old_cuts_bin"):
        if b.get(key):
            try:
                out.append(proj.resolve_bin(root, b[key]))
            except (FileNotFoundError, LookupError):
                pass
    return out


def find_sequence(project, sequence=None):
    """(bin path, Item) — by exact name anywhere in the project, or the newest sequence in CURRENT CUT."""
    root = proj.find_project(project)
    name = os.path.basename(root)
    if not sequence:
        cuts = _cuts_bins(root, name)
        if not cuts:
            raise OutputRefused("no sequence given and the bible names no bins.current_cut_bin")
        s = binread.read_bin(cuts[0], with_media=True, with_refs=True)
        # Avid's own AAF export adds '<cut>.Exported.NN' to the cut's bin (2026-11-09): never the live cut
        seqs = sorted((i for i in s.items if i.kind == "sequence" and not EXPORTED.search(i.name)),
                      key=lambda i: i.modified or "", reverse=True)
        if not seqs:
            raise OutputRefused("CURRENT CUT holds no sequence")
        from .versioncut import made_later, too_close
        by = [{"name": i.name, "created": getattr(i, "created", None)} for i in seqs]
        if len(seqs) > 1 and (too_close(seqs[0].modified, seqs[1].modified) or made_later(by[:1], by[1:])):
            raise OutputRefused(f"CURRENT CUT holds {len(seqs)} sequences and their dates cannot tell which is the live one "
                                f"({seqs[0].name!r}, {seqs[1].name!r}): name the sequence")
        return cuts[0], seqs[0], len(seqs)
    hits = []
    for b in proj.list_bins(root):
        s = binread.read_bin(b["path"], with_media=False)
        for i in s.items:
            if i.kind == "sequence" and i.name == sequence:
                hits.append(b["path"])
    if not hits:
        raise OutputRefused(f"no sequence named {sequence!r} in {name}")
    if len(hits) > 1:
        if len(set(hits)) == 1:
            raise OutputRefused(f"{len(hits)} sequences are named {sequence!r} in {os.path.basename(hits[0])}; rename one first")
        raise OutputRefused(f"{sequence!r} is in several bins: {sorted({os.path.basename(h) for h in hits})}; rename one first")
    s = binread.read_bin(hits[0], with_media=True, with_refs=True)
    return hits[0], next(i for i in s.items if i.kind == "sequence" and i.name == sequence), 1


def preflight(item):
    """Problems that stop or crash an export, from what the sequence PLAYS (linked media)."""
    missing, network = set(), set()
    for m in item.media or []:
        if m.get("kind") != "linked" or not m.get("path"):
            continue
        p = m["path"]
        if paths.is_denied(p) or paths.on_network(p):
            network.add(p)                     # never stat a network path from here
        elif m.get("exists") is False or not os.path.exists(p):
            missing.add(p)
    probs = []
    if missing:
        probs.append({"rule": "linked_media_missing", "count": len(missing),
                      "files": sorted(os.path.basename(p) for p in missing)[:8],
                      "fix": "relink the master clips to the files' new folder, then export"})
    if network:
        probs.append({"rule": "linked_media_network", "count": len(network), "files": sorted(network)[:4],
                      "fix": "copy to the local media drive and relink (an export crashed when the NAS dropped, 09-18)"})
    return probs


# the editor 2026-11-07: two kinds of output. Avid presets made that day on the test Mac (MOV, project raster + rate,
# Rec.709 legal, all tracks, stereo PCM 48k/24): BR Preview = DNx LB 8-bit (fast intermediate; Binrunner
# burns the sequence timecode into a client H.264), BR Master = ProRes 422 HQ 10-bit, no burn.
PROFILES = {
    "preview": {"export_setting": "BR Preview", "burn_in": True, "stage": "REVIEW"},
    "master": {"export_setting": "BR Master", "burn_in": False, "stage": "MASTER"},
    # Phase 3 sound turnover (2026-11-09, duplicate): Avid's 'AAF' preset = linked-media AAF, verified (18 sound + 1 picture
    # tracks, length = the cut). 'Export To Pro Tools' (embedded media) rendered its reference video and then wrote NO
    # AAF with "stop if offline media" set: pass export_setting='Export To Pro Tools' only once the cut is fully online.
    "turnover": {"export_setting": "AAF", "burn_in": False, "stage": "TURNOVER"},
}


def verify_aaf(path, length_frames, fps):
    """An exported AAF: one top-level composition as long as the cut (+-2 frames), with sound tracks.
    -> (probe, ok, problems). Reads the file with pyaaf2; never writes it."""
    import aaf2
    try:
        with aaf2.open(path, "r") as f:
            comps = list(f.content.toplevel())
            if not comps:
                return {}, False, ["the AAF holds no top-level composition"]
            c = comps[0]
            sound = [s for s in c.slots if str(getattr(s, "media_kind", "")) == "Sound"]
            pic = [s for s in c.slots if str(getattr(s, "media_kind", "")) == "Picture"]
            longest = 0.0
            for s in sound + pic:
                try:
                    longest = max(longest, float(s.segment.length) / float(s.edit_rate) * fps)
                except Exception:
                    pass
            try:
                essence = len(list(f.content.essencedata))
            except Exception:
                essence = None
            probe = {"composition": c.name, "sound_tracks": len(sound), "picture_tracks": len(pic),
                     "length_frames": int(round(longest)), "embedded_essence": essence, "size": os.path.getsize(path)}
    except Exception as e:
        return {}, False, [f"AAF unreadable: {type(e).__name__}: {e}"]
    bad = []
    if not sound:
        bad.append("the AAF carries no sound tracks")
    if abs(probe["length_frames"] - length_frames) > 2:
        bad.append(f"AAF runs {probe['length_frames']} frames, the cut {length_frames}")
    return probe, not bad, bad


def _bible_outputs(name, profile=None):
    o = (biblemod.load(name) or {}).get("outputs") or {}
    prof = {**PROFILES.get(profile or "", {}), **((o.get("profiles") or {}).get(profile or "") or {})}
    if profile and not prof:
        raise OutputRefused(f"unknown output profile {profile!r}; known: {sorted(PROFILES)}")
    return {"export_setting": prof.get("export_setting") or o.get("export_setting"),
            "container": o.get("container", "mov"),
            "burn_in": prof.get("burn_in", o.get("burn_in", True)), "stage": prof.get("stage"),
            "stages": o.get("stages") or ["REVIEW", "RC", "FC", "NETWORK", "MASTER"]}


def plan(project, sequence=None, stage=None, export_setting=None, to=None, out_dir=None, burn_in=None, day=None,
         allow_missing=False, profile=None):
    root = proj.find_project(project)
    name = os.path.basename(root)
    cfg = _bible_outputs(name, profile)
    stage = stage or cfg.get("stage") or "REVIEW"
    bin_path, item, n_current = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    from .notesin import sequence_map
    sm = sequence_map(bin_path, mob_id=item.mob_id) or {}
    tc0 = int(sm.get("tc_start") or 0)
    drop = bool(sm.get("tc_drop"))
    day = day or dt.date.today().strftime("%y%m%d")
    folder = check_out_dir(out_dir or os.path.join(OUT_ROOT, name, day))
    taken = os.listdir(folder) if os.path.isdir(folder) else []
    base = version_name(item.name, stage, day, taken)
    p = {"project": name, "project_path": root, "sequence": item.name, "mob_id": item.mob_id, "bin": os.path.relpath(bin_path, root),
         "length_frames": item.length, "edit_rate": item.edit_rate, "fps": round(fps, 3),
         "duration": frames_to_tc(item.length, nominal), "tc_start": frames_to_tc(tc0, nominal, drop),
         "tc_end": frames_to_tc(tc0 + item.length, nominal, drop), "drop_frame": drop, "stage": stage, "out_dir": folder, "file_name": base,
         "export_setting": export_setting or cfg["export_setting"], "burn_in": cfg["burn_in"] if burn_in is None else burn_in,
         "review_copy": os.path.join(folder, base + "_TCW.mp4"), "to": list(to or []), "profile": profile,
         "problems": preflight(item), "notes": [], "allow_missing": bool(allow_missing)}
    if not sequence and n_current > 1:
        p["notes"].append(f"CURRENT CUT holds {n_current} sequences; took the newest. version_cut tidies that.")
    if not p["export_setting"]:
        p["notes"].append("no export setting named: pass export_setting, or set outputs.export_setting in the bible "
                          "(Avid's list is read live at apply)")
    if p["profile"] == "turnover":
        p["notes"].append("Avid's AAF export adds '<sequence>.Exported.NN' to the sequence's bin; Binrunner moves it to the "
                          "'AAF EXPORTS' bin right after and verifies the move (the editor 2026-11-09).")
    if profile in ("master", "turnover") and "_ONLINE_" not in item.name:
        # the editor 11-12 + 11-16: online cleanup runs before master/AAF turnovers; online_cleanup is duplicate-project-only, so on a
        # real project this is a WARNING, never a refusal (output may run on real projects: the editor 11-09).
        p["warnings"] = p.get("warnings", []) + [
            f"ONLINE CLEANUP NOT RUN: {item.name!r} is not an ONLINE copy. A {profile} export carries any muted clips, "
            "muted tracks, hidden video, locators and wrong-lane clips as they are. On the duplicate project run online_cleanup "
            "first; on a real project clean them by hand or accept them."]
    if "Copy." in item.name or ".Consolidated." in item.name:
        p["notes"].append("the sequence name carries an Avid suffix (.Copy/.Consolidated); the file name keeps it")
    return p


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    if r.returncode:
        return {"error": r.stderr[-300:]}
    j = json.loads(r.stdout or "{}")
    st = j.get("streams") or []
    return {"duration": float((j.get("format") or {}).get("duration") or 0),
            "video": [s.get("codec_name") for s in st if s.get("codec_type") == "video"],
            "audio": [s.get("codec_name") for s in st if s.get("codec_type") == "audio"],
            "size": next(([s.get("width"), s.get("height")] for s in st if s.get("codec_type") == "video"), None)}


def embedded_tc(path):
    """The start timecode Avid wrote into the exported file (its tmcd track) = Avid's own sequence TC."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream_tags=timecode:format_tags=timecode",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    try:
        j = json.loads(r.stdout or "{}")
    except ValueError:
        return None
    for st in (j.get("streams") or []) + [j.get("format") or {}]:
        tc = (st.get("tags") or {}).get("timecode")
        if tc:
            return tc
    return None


HEADER_ONLY = 1_200_000   # 2026-11-07: with offline frames Avid writes ftyp+free+1 MB reserve, then stops silently


def check_file(probe, length_frames, fps, tol_frames=2):
    """Pure: is the exported file the whole sequence? Returns (ok, problems)."""
    bad = []
    if probe.get("error"):
        return False, [f"ffprobe failed: {probe['error']}"]
    want = length_frames / fps
    if abs(probe.get("duration", 0) - want) > tol_frames / fps + 0.05:
        bad.append(f"duration {probe.get('duration', 0):.2f} s, sequence is {want:.2f} s")
    if not probe.get("video"):
        bad.append("no video stream")
    if not probe.get("audio"):
        bad.append("no audio stream")
    return not bad, bad


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def log_distribution(p, receipt):
    d = os.path.join(LOG_ROOT, p["project"])
    os.makedirs(d, exist_ok=True)
    row = {"at": dt.datetime.now().isoformat(timespec="seconds"), "sequence": p["sequence"], "mob_id": p["mob_id"],
           "stage": p["stage"], "file": receipt.get("export_file"), "review_copy": receipt.get("review_file"),
           "sha256": receipt.get("sha256"), "to": p["to"], "tc": f"{p['tc_start']}-{p['tc_end']}", "ok": receipt.get("ok")}
    with open(os.path.join(d, "distribution.jsonl"), "a") as f:
        f.write(json.dumps(row) + "\n")
    md = os.path.join(d, "distribution.md")
    new = not os.path.exists(md)
    with open(md, "a") as f:
        if new:
            f.write(f"# {p['project']} outputs\n\n| when | sequence | stage | file | to | ok |\n|---|---|---|---|---|---|\n")
        f.write(f"| {row['at']} | {row['sequence']} | {row['stage']} | {os.path.basename(row['review_copy'] or row['file'] or '-')} "
                f"| {', '.join(row['to']) or '-'} | {'yes' if row['ok'] else 'NO'} |\n")
    return d


def _exported(folder, base, before):
    """The file Avid wrote: new in the folder, named after base (Avid adds the extension)."""
    c = [f for f in os.listdir(folder) if f.startswith(base) and f not in before and not f.startswith(".")
         and not f.endswith("_TCW.mp4")]
    return os.path.join(folder, sorted(c)[0]) if c else None


def _idle(c):
    try:
        return c.call("GetAppInfo", {}).get("body", {}).get("app_busy_status", "Idle") in ("Idle", None)
    except Exception:
        return False          # the API blocks while Avid exports / shows a dialog


def wait_for_export(c, folder, base, before, length_s, poll=5.0, settle=3, step=None):
    """Until the new file exists, has stopped growing for `settle` polls and Avid is Idle again."""
    t0 = time.time()
    limit = t0 + max(600.0, 6 * length_s + 300)
    last, same, idle_nofile = -1, 0, 0
    while time.time() < limit:
        f = _exported(folder, base, before)
        if not f:
            # 2026-11-13: an ExportFile straight after an AAF export answered Completed and Avid never started it;
            # the loop then waited 50 min. No file after 90 s with Avid Idle throughout = the export was dropped.
            idle_nofile = idle_nofile + 1 if _idle(c) else 0
            if time.time() - t0 > 90 and idle_nofile * poll >= 60:
                return None
        if f:
            sz = os.path.getsize(f)
            same = same + 1 if sz == last and sz > 0 else 0
            last = sz
            if step:
                step(f"exporting {sz // (1 << 20)} MB")
            if same >= settle and _idle(c):
                return f
            if sz <= HEADER_ONLY and same >= 2 * settle and _idle(c):
                return f      # stalled after the header; the caller reports it
        time.sleep(poll)
    return None


def _seq_ids(path):
    s = binread.read_bin(path, with_media=False)
    if s.error:
        raise OutputRefused(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): i.name for i in s.items if i.kind == "sequence"}


def apply(p):
    from .mcapi import MCAPI
    from . import writer, prepmedia
    t0 = time.time()
    rc = {"started": dt.datetime.now().isoformat(timespec="seconds"), "notes": []}
    if p["problems"] and p.get("allow_missing"):
        rc["notes"].append("exported WITH known missing media (allow_missing): those shots show Media Offline -> "
                           + "; ".join(f"{x['rule']} x{x['count']}" for x in p["problems"]))
    elif p["problems"]:
        raise OutputRefused("preflight: " + "; ".join(f"{x['rule']} x{x['count']}" for x in p["problems"]))
    if not p["export_setting"]:
        raise OutputRefused("no export setting named (export_setting=..., or outputs.export_setting in the bible)")
    from .livebins import LiveBinError, Session
    root = p["project_path"]
    bin_path = os.path.join(root, p["bin"])
    f, tidy_bad = None, []
    with writer.job("output", p["project"]) as j:
        c = MCAPI(timeout=30.0)
        try:
            check_export(c, root)         # real projects allowed (the editor, 2026-11-09), but it must be the one planned
        except WriteRefused as e:
            raise OutputRefused(str(e))
        names = c.call("GetListOfExportSettings", {}).get("body", {}).get("setting_names", [])
        if p["export_setting"] not in names:
            raise OutputRefused(f"Avid has no export setting {p['export_setting']!r}; it has: {names}")
        os.makedirs(p["out_dir"], exist_ok=True)
        before = set(os.listdir(p["out_dir"]))
        s = Session(c, root, "output", [bin_path], export=True)
        try:
            with s:
                was = _seq_ids(bin_path)
                if norm_id(p["mob_id"]) not in was:
                    raise OutputRefused("the sequence is not in that bin any more: plan the export again")
                s.open(bin_path, read_only=not s.was_open)
                j.step("export")
                body = {"mob_id": api_id(p["mob_id"]), "file_name": p["file_name"], "export_settings_name": p["export_setting"],
                        "destination_path": p["out_dir"],
                        "option_flags": [] if p.get("allow_missing") else ["Export_StopIf_OfflineMedia"]}
                s.check()
                s.record("ExportFile", p["file_name"], "asked")
                try:
                    r = MCAPI(timeout=60.0).call("ExportFile", body)
                    h = r.get("header", {})
                    rc["api"] = {"status": h.get("status"), "task_id": h.get("task_id"), "error": h.get("error"),
                                 "warnings": h.get("warnings"), "path": r.get("body", {}).get("path")}
                    if h.get("status") == "Failed":
                        raise OutputRefused(f"ExportFile failed: {h.get('error')}")
                except OutputRefused:
                    raise
                except Exception as e:      # the call blocks while Avid exports: keep watching the folder
                    rc["notes"].append(f"ExportFile did not answer in 60 s ({type(e).__name__}); watching the folder")
                f = wait_for_export(c, p["out_dir"], p["file_name"], before, p["length_frames"] / p["fps"], step=j.step)
                # Avid writes the export's '.Exported.NN' copy into the bin in memory and saves it later (2026-11-09 race:
                # the copy reached disk after this check). Closing the bin makes Avid save it; then read the FILE.
                try:
                    s.save(bin_path)
                    added = {m: n for m, n in _seq_ids(bin_path).items() if m not in was}
                    from .aafexports import tidy, EXPORTED as _EXP
                    exp = {m: n for m, n in added.items() if _EXP.search(n)}
                    if added:
                        rc["bin_added"] = sorted(added.values())
                    if exp:
                        # the editor 2026-11-09: AAF turnovers may run on real projects only if Avid's copies go to their own bin
                        j.step("tidy")
                        rc["tidy"] = tidy(c, root, bin_path, ids=set(exp))
                        if not rc["tidy"]["ok"]:
                            tidy_bad.append("Avid's .Exported copy was not put away in AAF EXPORTS: " + rc["tidy"]["summary"])
                    other = sorted(n for m, n in added.items() if m not in exp)
                    if other:
                        rc["notes"].append(f"Avid added {other} to {os.path.basename(bin_path)} during the export; left in place.")
                except Exception as e:      # the file is there; what Avid left in the bin is not known
                    tidy_bad.append(f"the cut bin could not be checked for Avid's export copy: {type(e).__name__}: {str(e)[:160]}")
        except (LiveBinError, WriteRefused) as e:
            raise OutputRefused(str(e))
        rc["notes"] += s.notes
        rc["backup"] = s.backup
    if not f:
        rc.update(ok=False, summary="no exported file appeared (check Avid for a dialog)", seconds=round(time.time() - t0, 1))
        return rc
    rc["export_file"] = f
    ext = os.path.splitext(f)[1].lower()
    if ext in (".mov", ".mp4", ".mxf") and os.path.getsize(f) <= HEADER_ONLY:
        rc.update(ok=False, seconds=round(time.time() - t0, 1), problems=[
            "Avid wrote only the file header and stopped: frames in this cut are offline (a movie export cannot "
            "skip them, unlike AAF). Relink or replace the missing media, then export again"],
            summary="export STALLED after the header (offline media)")
        rc["log"] = log_distribution(p, rc)
        store.log_run(store.connect(), "output", p["project"], t0, False, rc["summary"], rc)
        return rc
    if ext == ".aaf" and p.get("profile") == "turnover":
        probe, ok, bad = verify_aaf(f, p["length_frames"], p["fps"])
    elif ext in (".aaf", ".omf", ".xml", ".edl", ".otio", ".ale"):
        # 2026-11-07: the test Mac's only presets were AAF, Export To Pro Tools and 'Untitled' (= AAF)
        probe, ok = {}, False
        bad = [f"export setting {p['export_setting']!r} writes {ext}, not a movie: make a QuickTime Movie export "
               "setting in Avid once (File > Output > Export to File, save it) and name it here"]
    else:
        probe = ffprobe(f)
        ok, bad = check_file(probe, p["length_frames"], p["fps"])
    if tidy_bad:
        ok, bad = False, bad + tidy_bad
    rc.update(probe=probe, problems=bad)
    tc_file = embedded_tc(f) if probe and ext != ".aaf" else None
    rc["tc_in_file"] = tc_file
    burn_tc0 = p["tc_start"]
    if tc_file and tc_file.replace(";", ":") != p["tc_start"].replace(";", ":"):
        rc["notes"].append(f"Avid's file timecode {tc_file} differs from the bin's {p['tc_start']}: burned Avid's")
        burn_tc0 = tc_file
    elif tc_file and (";" in tc_file) != (";" in p["tc_start"]):
        rc["notes"].append(f"drop-frame mismatch: file {tc_file} vs bin {p['tc_start']} (bin flag parse); burned Avid's")
        burn_tc0 = tc_file
    rc["tc_burned"] = burn_tc0 if p["burn_in"] else None
    if ok and p["burn_in"]:
        j_ = prepmedia.burn_tc(f, out=p["review_copy"], start_tc=burn_tc0, rate=ff_rate(p["fps"]), apply=True)
        rc["review_file"] = j_.get("output") if j_.get("ok") else None
        if rc["review_file"]:
            ok2, bad2 = check_file(ffprobe(rc["review_file"]), p["length_frames"], p["fps"])
            ok = ok and ok2
            rc["problems"] += [f"review copy: {b}" for b in bad2]
        else:
            ok, rc["tc_burned"] = False, None
            rc["problems"].append(f"the timecode burn failed ({j_.get('error') or 'no file'}); only the clean export exists")
    deliver = rc.get("review_file") or f
    rc["sha256"] = _sha(deliver)
    rc.update(ok=ok, seconds=round(time.time() - t0, 1),
              summary=(f"{os.path.basename(deliver)} ({p['duration']}, {p['tc_start']}) ready"
                       + (f" for {', '.join(p['to'])}" if p["to"] else "")) if ok else
                      f"output NOT verified: {'; '.join(rc['problems'])}")
    rc["log"] = log_distribution(p, rc)
    store.log_run(store.connect(), "output", p["project"], t0, ok, rc["summary"], rc)
    return rc


def output(project, sequence=None, stage=None, export_setting=None, to=None, apply_=False, out_dir=None, burn_in=None,
           allow_missing=False, profile="preview"):
    from . import writer
    from .livebins import planned
    try:
        p = plan(project, sequence, stage, export_setting, to, out_dir, burn_in, allow_missing=allow_missing,
                 profile=profile)
    except OutputRefused as e:
        return {"ok": False, "refused": str(e)}
    if not apply_:
        return {**p, "mode": "plan only (apply=true exports)"}
    try:
        with planned(p, lambda: plan(project, sequence, stage, export_setting, to, out_dir, burn_in, allow_missing=allow_missing,
                                     profile=profile)):
            return {**p, **apply(p)}
    except (OutputRefused, writer.WriterBusy) as e:
        return {**p, "refused": str(e), "ok": False}
