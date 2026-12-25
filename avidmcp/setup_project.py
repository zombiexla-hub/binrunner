"""project_setup: turn folders of camera files into a project that is ready to cut.

  stage="plan"    reads every video in `sources` and lists the shots (the same shot twice counts once), their shoot days,
                  and what would be made
  stage="prep"    apply=true: runs in the background. Every shot becomes a ProRes LT file at one frame rate, Rec.709,
                  upright, two mono sound tracks, time of day as timecode. New files; the camera files are only read.
  stage="status"  how far it is;  stage="stop" ends it after the shot that is running
  stage="build"   apply=true, the project open in Avid: the bins in their folders, the clips linked with shoot day and
                  camera filled in, and one string-out per shoot day that Avid assembles itself.
Every stage picks up where it was. Avid has no command that makes a project: make the empty one in Avid first."""
from __future__ import annotations
import collections, datetime as dt, hashlib, json, os, re, shutil, subprocess, sys, time

from . import binread, cutwalk, groups, guard, livebins, mcapi, newbin, output, paths, project as proj, seqbuild, store, writer
from .batchexport import RATES
from .mobid import api_id, norm_id

TOOL = "project_setup"
MOVIES = (".mov", ".mp4", ".m4v", ".mts", ".mxf", ".avi")
STANDARD = {(3840, 2160), (2160, 3840), (1920, 1080), (1080, 1920)}        # frame sizes Avid reads as they are
BINS = ["03 MUSIC", "04 SFX", "05 GFX", "06 CUTS/CURRENT CUT", "06 CUTS/OLD CUTS", "07 EXPORTS"]
SPLICE = 6215                                                              # Avid's Splice-in
PACE = 1.2                                                                 # calls closer together have crashed Avid's monitor


# ───────── the shots ─────────

def shot_time(c):
    """The moment a clip was shot, in the shoot's own time zone when the camera wrote it, else in this Mac's."""
    try:
        t = dt.datetime.fromisoformat(str(c).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone() if str(c).strip().endswith("Z") else t


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], capture_output=True, text=True, timeout=180)
    j = json.loads(r.stdout or "{}")
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    f = j.get("format", {})
    secs = float(f.get("duration") or 0)
    if not v or not secs:
        return None
    n, d = (float(x) for x in (v.get("avg_frame_rate") or "0/1").split("/"))
    rot = next((int(s["rotation"]) for s in v.get("side_data_list", []) if "rotation" in s), 0)
    w, h = (v["height"], v["width"]) if abs(rot) % 180 == 90 else (v["width"], v["height"])
    t = f.get("tags", {})
    return {"path": path, "size": os.path.getsize(path), "secs": secs, "fps": n / d if d else 0, "w": w, "h": h, "rot": rot,
            "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"), "channels": next((s.get("channels") or 2 for s in j["streams"] if s.get("codec_type") == "audio"), 0),
            "shot": t.get("com.apple.quicktime.creationdate") or t.get("creation_time"), "camera": t.get("com.apple.quicktime.model") or ""}


def fingerprint(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        h = hashlib.sha1(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(size - (1 << 20)); h.update(f.read(1 << 20))
    return f"{size}-{h.hexdigest()}"


def shots(files, rate):
    """(shots in shooting order, files left out and why)."""
    rows, out, same = [], [], {}
    for p in files:
        try:
            r = probe(p)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            r = None
        if not r:
            out.append({"file": p, "why": "no picture that can be read"}); continue
        t = shot_time(r["shot"]) if r["shot"] else None
        r["dated"] = bool(t)
        t = t or dt.datetime.fromtimestamp(os.path.getmtime(p)).astimezone()
        keys = [fingerprint(p)] + ([f"{r['shot']} {r['secs']:.1f}"] if r["dated"] else [])       # the second: the same shot exported again
        twin = next((same[k] for k in keys if k in same), None)
        if twin:
            out.append({"file": p, "why": f"same shot as {os.path.basename(twin)}"}); continue
        same.update({k: p for k in keys})
        r.update(day=t.strftime("%Y-%m-%d"), tc=t.strftime("%H:%M:%S") + ":00", when=t.isoformat(), slow=r["fps"] >= 90)
        r["out_secs"] = r["secs"] * (r["fps"] / seqbuild.exact_rate(rate) if r["slow"] else 1)
        rows.append(r)
    rows.sort(key=lambda r: (r["when"], r["path"]))
    used = set()
    for r in rows:
        stem = r["day"].replace("-", "") + "_" + (re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(os.path.basename(r["path"]))[0]).strip("_") or "CLIP")
        n, name = 2, stem
        while name.upper() in used:
            name, n = f"{stem}_{n}", n + 1
        used.add(name.upper()); r["name"] = name
    return rows, out


def frame(w, h):
    """The frame a shot is written in: its own when Avid reads it as it is, else the nearest that Avid does, with black bars."""
    if (w, h) in STANDARD:
        return w, h
    big = max(w, h) > 1920
    a, b = (3840, 2160) if big else (1920, 1080)
    return (a, b) if w >= h else (b, a)


def plan(project, sources, prefix=None, rate="23.976", out_dir=None, bins=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    no = lambda why: {"ok": False, "stage": "plan", "refused": why}
    if str(rate) not in RATES:
        return no(f"rate is one of {', '.join(RATES)}")
    prefix = prefix or re.sub(r"_BR$", "", pname)
    if not re.fullmatch(r"[\w-]{1,30}", prefix):
        return no("prefix is the short name in front of the day string-outs: letters, digits, - and _")
    extra = BINS if bins is None else list(bins)
    if any(not re.fullmatch(r"[^/\\:.][^/\\:]*(/[^/\\:.][^/\\:]*)?", b) for b in extra):
        return no("a bin is written as NAME or FOLDER/NAME")
    files = []
    for s in [sources] if isinstance(sources, str) else list(sources or []):
        s = os.path.expanduser(s)
        if paths.is_denied(s) or paths.on_network(s):
            return no(f"{s} is on a network volume: copy the camera files to a local drive first")
        if not os.path.exists(s):
            return no(f"{s} does not exist")
        files += [s] if os.path.isfile(s) else [os.path.join(dp, f) for dp, dn, fs in os.walk(s) for f in fs if not f.startswith(".") and f.lower().endswith(MOVIES)]
    try:
        folder = output.check_out_dir(out_dir or os.path.join(output.OUT_ROOT, pname, "PRORES_LT"))
    except output.OutputRefused as e:
        return no(str(e))
    files = sorted({os.path.realpath(f) for f in files if not paths.inside(f, folder)})
    rows, left = shots(files, rate)
    if not rows:
        return no("no video files in the sources")
    for r in rows:
        r["out"] = os.path.join(folder, r["day"], r["name"] + ".mov")
        r["frame"] = frame(r["w"], r["h"])
    gb = sum(r["out_secs"] * 12e6 * r["frame"][0] * r["frame"][1] / (1920 * 1080) * seqbuild.exact_rate(rate) / 24 for r in rows) / 1e9
    run = os.path.join(newbin.REPORT_DIR, pname, "setup_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(run)
    json.dump({"project": pname, "prefix": prefix, "rate": str(rate), "folder": folder, "bins": extra, "shots": rows, "left_out": left, "gb": gb}, open(os.path.join(run, "run.json"), "w"), indent=1)
    days = collections.Counter(r["day"] for r in rows)
    notes = [t.format(n) for n, t in ((sum(not r["dated"] for r in rows), "{} shots carry no shooting date: the file's own date was used"),
                                     (sum(r["slow"] for r in rows), "{} shots are slow motion: played at the project's rate, without sound"),
                                     (sum((r["w"], r["h"]) != tuple(r["frame"]) for r in rows), "{} shots have a frame size Avid does not read as it is: fitted with black bars"),
                                     (sum(not r["channels"] for r in rows), "{} shots have no sound: silent tracks are added")) if n]
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {len(rows)} shots, {len(days)} days", {"run": run})
    return {"ok": True, "stage": "plan", "run": run, "shots": len(rows), "days": len(days), "first_day": min(days), "last_day": max(days), "minutes": round(sum(r["out_secs"] for r in rows) / 60, 1),
            "media_folder": folder, "about_gb": round(gb, 1), "left_out": left[:20], "left_out_count": len(left), "notes": notes, "bins": sorted(all_bins(rows, extra)),
            "next": "stage='prep' with apply=true makes the media in the background; then open the project in Avid for stage='build'"}


# ───────── the media ─────────

def command(r, dst, rate, apple=True):
    """apple: Apple's own ProRes encoder; otherwise ffmpeg's."""
    apple = apple and sys.platform == "darwin"
    fps = RATES[str(rate)].replace("//", "/")
    w, h = r["frame"]
    fit = [] if (r["w"], r["h"]) == (w, h) else [f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black", "setsar=1"]
    sound = bool(r["channels"]) and not r["slow"]
    a, vf, tags = [], fit + ["format=yuv422p10le"], ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    if r["hdr"]:                                                   # the Mac's own HDR to Rec.709 conversion
        a = ["-display_rotation", "0", "-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld"]
        turn = {90: "cclock", 270: "clock", 180: "reversal"}.get(r["rot"] % 360)
        vf = [f"transpose_vt=dir={turn}"] if turn else []
        vf.append("scale_vt=color_matrix=bt709:color_primaries=bt709:color_transfer=bt709")
        if fit or not apple:
            vf += ["hwdownload", "format=p010le"] + fit + ["format=yuv422p10le"]
        else:
            tags = []
    if r["slow"]:
        vf.append(f"setpts=PTS*{r['fps'] / seqbuild.exact_rate(rate):.6f}")
    a += ["-i", r["path"]] + ([] if sound else ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
    pan = "pan=stereo|c0=c0|c1=c0" if sound and r["channels"] == 1 else "pan=stereo|c0=c0|c1=c1"
    graph = f"[0:v:0]{','.join(vf)}[v];[{0 if sound else 1}:a:0]aresample=48000:async=1:first_pts=0,{pan},channelsplit=channel_layout=stereo[L][R]"
    utc = dt.datetime.fromisoformat(r["when"]).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    coder = ["-c:v", "prores_videotoolbox", "-profile:v", "lt"] if apple else ["-c:v", "prores_ks", "-profile:v", "lt", "-vendor", "apl0"]
    return ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y", *a, "-filter_complex", graph, "-map", "[v]", "-map", "[L]", "-map", "[R]", *([] if sound else ["-shortest"]),
            "-r", fps, "-fps_mode", "cfr", *coder, *tags, "-c:a", "pcm_s24le", "-ar", "48000", "-map_metadata", "-1", "-metadata", f"creation_time={utc}",
            "-timecode", r["tc"], "-movflags", "+write_colr", "-f", "mov", dst]


def measured(path, r, rate):
    """(frames, None) of a finished file, or (0, what is wrong with it)."""
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,nb_frames,channels", "-of", "json", path], capture_output=True, text=True)
    j = json.loads(p.stdout or "{}")
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = [s.get("channels") for s in j.get("streams", []) if s.get("codec_type") == "audio"]
    if not v:
        return 0, "no picture"
    n, secs = int(v.get("nb_frames") or 0), float(j["format"].get("duration") or 0)
    why = (f"{secs:.2f} s long, {r['out_secs']:.2f} s expected" if not n or abs(secs - r["out_secs"]) > max(0.25, 0.01 * r["out_secs"]) else
           "wrong frame rate" if v["r_frame_rate"] != RATES[str(rate)].replace("//", "/") else
           "wrong frame size" if [v["width"], v["height"]] != list(r["frame"]) else "not two mono tracks" if a != [1, 1] else None)
    return (0, why) if why else (n, None)


def convert(r, rate):
    part = os.path.join(os.path.dirname(r["out"]), "." + r["name"] + ".part.mov")
    os.makedirs(os.path.dirname(r["out"]), exist_ok=True)
    try:
        p = subprocess.run(command(r, part, rate), capture_output=True, text=True)
        if p.returncode and sys.platform == "darwin":              # Apple's encoder is missing on some Macs (virtual ones): use ffmpeg's
            q = subprocess.run(command(r, part, rate, apple=False), capture_output=True, text=True)
            p = p if q.returncode else q
        n, why = measured(part, r, rate) if p.returncode == 0 else (0, "ffmpeg: " + p.stderr[-300:])
        if not why:
            os.replace(part, r["out"])
        return n, why
    finally:
        if os.path.exists(part):
            os.remove(part)


def _log(run):
    """{shot name: its last line} from the prep log."""
    f = os.path.join(run, "prep.jsonl")
    return {x["name"]: x for x in map(json.loads, open(f))} if os.path.exists(f) else {}


def running(run):
    try:
        pid = open(os.path.join(run, "pid")).read().strip()
        return "avidmcp.setup_project" in subprocess.run(["ps", "-p", pid, "-o", "command="], capture_output=True, text=True).stdout
    except OSError:
        return False


def _left(run, r):
    done = _log(run)
    return [s for s in r["shots"] if not (done.get(s["name"], {}).get("ok") and os.path.exists(s["out"]))]


def prep(run, r, apply):
    todo = _left(run, r)
    out = {"ok": True, "stage": "prep", "run": run, "shots": len(r["shots"]), "to_make": len(todo), "media_folder": r["folder"]}
    no = lambda why: {**out, "ok": False, "refused": why}
    if running(run):
        return no("already running: stage='status' shows how far it is")
    if todo and any(s["hdr"] for s in todo) and sys.platform != "darwin":
        return no("HDR shots need a Mac for the conversion to Rec.709")
    clash = [s["out"] for s in todo if os.path.exists(s["out"]) and s["name"] not in _log(run)]
    if clash:
        return no(f"{len(clash)} files are already in the media folder and were not made by this plan, first {clash[0]}: give another out_dir")
    up = r["folder"]
    while not os.path.isdir(up):
        up = os.path.dirname(up)
    need, free = r["gb"] * len(todo) / len(r["shots"]) * 1.1, shutil.disk_usage(up).free / 1e9
    if need > free:
        return no(f"about {need:.0f} GB are needed on that drive, {free:.0f} GB are free")
    if not apply or not todo:
        return {**out, "applied": False, "next": "apply=true starts it in the background" if todo else "every shot is ready: open the project in Avid for stage='build'"}
    if os.path.exists(os.path.join(run, "stop")):
        os.remove(os.path.join(run, "stop"))
    top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([top] + [x for x in [os.environ.get("PYTHONPATH")] if x]))
    with open(os.path.join(run, "prep.out"), "a") as log:
        w = subprocess.Popen([sys.executable, "-m", "avidmcp.setup_project", run], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=env)
    open(os.path.join(run, "pid"), "w").write(str(w.pid))
    return {**out, "applied": True, "next": "stage='status' shows how far it is"}


def work(run):
    r, t0 = json.load(open(os.path.join(run, "run.json"))), time.time()
    for s in _left(run, r):
        if os.path.exists(os.path.join(run, "stop")):
            break
        try:
            n, why = convert(s, r["rate"])
        except Exception as e:                                     # one bad file never ends the run
            n, why = 0, f"{type(e).__name__}: {str(e)[:300]}"
        with open(os.path.join(run, "prep.jsonl"), "a") as f:
            f.write(json.dumps({"name": s["name"], "ok": not why, "frames": n, "why": why}) + "\n")
    left = _left(run, r)
    store.log_run(store.connect(), TOOL, r["project"], t0, not left, f"prep: {len(r['shots']) - len(left)} of {len(r['shots'])} shots", {"run": run})


def status(run, r):
    left, log = _left(run, r), _log(run)
    built = json.load(open(os.path.join(run, "built.json"))) if os.path.exists(os.path.join(run, "built.json")) else None
    return {"ok": True, "stage": "status", "run": run, "running": running(run), "shots": len(r["shots"]), "ready": len(r["shots"]) - len(left),
            "failed": [{"shot": s["name"], "why": log[s["name"]]["why"]} for s in left if s["name"] in log][:20], **({"build": built} if built else {})}


# ───────── the project ─────────

def footage_bin(s): return f"01 FOOTAGE/FOOTAGE {s['day'][:4]}"


def day_bin(day): return f"02 DAY STRINGOUTS/DAYS {day[:4]}"


def all_bins(rows, extra):
    return list(dict.fromkeys([footage_bin(s) for s in rows] + [day_bin(s["day"]) for s in rows] + list(extra)))


def by_day(rows):
    out = {}
    for s in rows:
        out.setdefault(s["day"], []).append(s)
    return out


def _tc(tc, fps):
    h, m, s, f = (int(x) for x in tc.replace(";", ":").split(":"))
    return ((h * 60 + m) * 60 + s) * round(fps) + f


def _viewers(c):
    return {m.get("view_type", "Source"): m for m in (c.call("GetViewerMobs", {}).get("body") or {}).get("mobs", [])}


def _is(v, side, mid):
    return norm_id(str((v.get(side) or {}).get("mob_id") or "0")) == norm_id(mid)


def _calm(c):
    """Avid has finished what it was doing and redrawn its monitors."""
    b = groups._wait_idle(c, 60)
    if b != "Idle":
        raise livebins.LiveBinError(f"Avid is busy ({b})")
    livebins.settle(PACE)


def _front():
    if groups._frontmost() != "AvidMediaComposer":
        groups._activate_avid()
    if groups._frontmost() != "AvidMediaComposer":
        raise livebins.LiveBinError("Avid has to be the front app while the string-outs are assembled")


def assemble(s, dest, name, clips, fps):
    """A new sequence `name` in the open bin `dest`: each (mob id, frames) loaded in the source monitor and spliced in by Avid."""
    c = s.c
    seq = (s.change("CreateSequence", {"templateName": "Default Template", "binPath": dest, "name": name}, name).get("body") or {}).get("mobId")
    if not seq:
        raise livebins.LiveBinError(f"Avid did not make the sequence {name}")
    _calm(c)
    if not _is(_viewers(c), "Record", seq):
        s.change("LoadMobsIntoViewer", {"mob_ids": [api_id(seq)], "view_type": "Record"}, name)
        _calm(c)
    at = lambda: _tc(_viewers(c)["Record"]["current_timecode"], fps)
    if not _is(_viewers(c), "Record", seq):
        raise livebins.LiveBinError(f"{name} did not load into the record monitor")
    start, pos = at(), 0
    for mid, n in clips:
        s.change("LoadMobsIntoViewer", {"mob_ids": [api_id(mid)], "view_type": "Source"}, mid)
        _calm(c)
        v = _viewers(c)
        if not _is(v, "Source", mid) or not _is(v, "Record", seq):
            raise livebins.LiveBinError(f"{name}: the monitors do not hold the clip and the sequence")
        if at() - start != pos:
            s.change("SetPosition", {"mob_id": api_id(seq), "offset": pos}, pos)
            _calm(c)
            if at() - start != pos:
                raise livebins.LiveBinError(f"{name}: the record monitor is not at the end of the sequence")
        _front()
        s.change("DoCommand", {"commandId": SPLICE}, "Splice-in")
        _calm(c)
        for _ in range(10):
            if at() - start > pos:
                break
            livebins.settle(0.5)
        if at() - start != pos + n:                                # never splice again: the clip may be in
            raise livebins.LiveBinError(f"{name}: after the splice the sequence is {at() - start} frames long, {pos + n} expected")
        pos += n
    return seq


def day_problem(path, mob_id, clips, rate):
    """What is wrong with a saved day string-out, or None."""
    it = next((i for i in binread.read_bin(path, with_media=False).items if norm_id(i.mob_id) == norm_id(mob_id)), None)
    if it is None:
        return "not in the saved bin"
    if abs(float(it.edit_rate) - seqbuild.exact_rate(rate)) > 0.01:
        return f"it runs at {it.edit_rate}, the media at {rate}: the project has another frame rate"
    uses, want, pos = cutwalk.walk(path, mob_id)["uses"], [], 0
    for mid, n in clips:
        want.append((pos, n, norm_id(mid), 0)); pos += n
    for t in ("V1", "A1", "A2"):
        if sorted((u["rec"], u["len"], norm_id(u["mob"]), u["src_in"]) for u in uses if u["track"] == t) != want:
            return f"{t} does not hold the day's {len(clips)} shots in order"
    return None


def _bin_items(path):
    s = binread.read_bin(path, with_media=True)
    if s.error:
        raise livebins.LiveBinError(f"cannot read {os.path.basename(path)}: {s.error}")
    return s.items


def _linked(path):
    return {os.path.realpath(m["path"]): i.mob_id for i in _bin_items(path) if i.kind == "clip" for m in i.media or [] if m.get("path")}


def build(project, run, r, apply=False):
    t0 = time.time()
    root = proj.find_project(project)
    pname, log = guard.project_name(root), _log(run)
    left = _left(run, r)
    rel = lambda b: os.path.join(root, b + ".avb")
    bins, days = all_bins(r["shots"], r["bins"]), by_day(r["shots"])
    out = {"ok": True, "stage": "build", "run": run, "project": pname, "new_bins": [b for b in bins if not os.path.exists(rel(b))], "shots": len(r["shots"]), "days": len(days), "prefix": r["prefix"]}
    if running(run):
        return {**out, "ok": False, "refused": "the media is still being made: stage='status' shows how far it is"}
    if left:
        return {**out, "ok": False, "refused": f"{len(left)} shots have no media yet (stage='status' says why); first {left[0]['name']}"}
    if not apply:
        return {**out, "applied": False, "next": f"apply=true with {pname} open in Avid. Leave Avid alone while it works"}
    done, state = {}, os.path.join(run, "built.json")
    links, problem, s = {}, None, None
    try:
        with writer.job(TOOL, pname):
            c = mcapi.MCAPI(timeout=90.0)
            guard.check_write(c, root)
            for b in out["new_bins"]:
                os.makedirs(os.path.dirname(rel(b)), exist_ok=True)              # Avid makes no folders
                guard.check_write(c, root)
                livebins.create_bin(c, root, b)
            foot = list(dict.fromkeys(footage_bin(x) for x in r["shots"]))
            work_bins = [rel(b) for b in foot + list(dict.fromkeys(map(day_bin, days)))]
            with livebins.Session(c, root, TOOL, work_bins, steady=True) as s:
                for b in foot:
                    p, new = rel(b), []
                    have = _linked(p)
                    s.open(p)
                    for x in (x for x in r["shots"] if footage_bin(x) == b):
                        if os.path.realpath(x["out"]) in have:
                            continue
                        mid = (s.change("LinkFile", {"file_path": x["out"], "destination_bin": p}, x["name"]).get("body") or {}).get("mob_id")
                        if not mid:
                            raise livebins.LiveBinError(f"Avid did not link {x['name']}")
                        note = f"{'VERTICAL' if x['h'] > x['w'] else 'HORIZONTAL'} {x['w']}x{x['h']} | {x['camera'] or 'camera unknown'} | {os.path.basename(x['path'])}"
                        for col, val in (("Shoot Date", x["day"]), ("Comments", note)):
                            s.change("SetMobInfo", {"mob_id": mid, "column": {"column_name": col, "column_value": val}}, f"{x['name']}: {col}")
                        new.append(x)
                    s.save(p, wait=bool(new))
                    links.update(_linked(p))
                    lost = [x["name"] for x in new if os.path.realpath(x["out"]) not in links]
                    if lost:
                        raise livebins.LiveBinError(f"{b}: the saved bin does not hold {', '.join(lost[:5])}")
                for day, rows in days.items():
                    name, p = f"{r['prefix']}_DAY_{day.replace('-', '')[2:]}", rel(day_bin(day))
                    clips = [(links[os.path.realpath(x["out"])], log[x["name"]]["frames"]) for x in rows]
                    old = {i.name: i.mob_id for i in _bin_items(p) if i.kind == "sequence"}
                    mine = [n for n in old if re.fullmatch(re.escape(name) + r"(_r\d+)?", n)]
                    good = next((n for n in mine if not day_problem(p, old[n], clips, r["rate"])), None)
                    if good:
                        done[day] = good; continue
                    if mine:                                                     # an unfinished one stays; the new one gets its own name
                        last = max(int((re.search(r"_r(\d+)$", n) or [0, 1])[1]) for n in mine)
                        name += f"_r{last + 1}"
                    for b in dict.fromkeys(footage_bin(x) for x in rows):         # Avid loads clips from open bins only
                        if not livebins.is_open(c, rel(b)):
                            s.open(rel(b))
                    s.open(p)
                    seq = assemble(s, p, name, clips, seqbuild.exact_rate(r["rate"]))
                    s.save(p)
                    why = day_problem(p, seq, clips, r["rate"])
                    if why:
                        raise livebins.LiveBinError(f"{name}: {why}")
                    done[day] = name
    except (guard.WriteRefused, livebins.LiveBinError, writer.WriterBusy, groups.GroupRefused) as e:
        problem = str(e)
    except Exception as e:                                         # Avid stopped answering: say how far it got
        problem = f"{type(e).__name__}: {str(e)[:300]}"
    res = {**out, "ok": not problem, "applied": True, "linked": len(links), "days_done": len(done), "day_sequences": list(done.values())[:20],
           "backup": getattr(s, "backup", None), "notes": getattr(s, "notes", [])}
    if problem:
        res.update(refused=problem, next="stage='build' again picks up where it was; a string-out that was not finished stays in its bin under its own name")
    json.dump({k: res[k] for k in ("ok", "linked", "days_done", "days")}, open(state, "w"))
    store.log_run(store.connect(), TOOL, pname, t0, not problem, f"build: {len(links)} linked, {len(done)} of {len(days)} days", {"run": run})
    return res


def project_setup(project, stage="plan", apply=False, sources=None, prefix=None, rate="23.976", out_dir=None, bins=None, run=None):
    if stage == "plan":
        return plan(project, sources, prefix, rate, out_dir, bins) if sources else {"ok": False, "stage": "plan", "refused": "stage='plan' needs sources: the folders with the camera files"}
    if stage not in ("prep", "status", "stop", "build"):
        return {"ok": False, "refused": f"unknown stage {stage!r} (plan, prep, status, stop, build)"}
    run = newbin.run_folder(guard.project_name(proj.find_project(project)), "setup", run)
    r = json.load(open(os.path.join(run, "run.json")))
    if stage == "prep":
        return prep(run, r, apply)
    if stage == "status":
        return status(run, r)
    if stage == "stop":
        open(os.path.join(run, "stop"), "w").close()
        return {"ok": True, "stage": "stop", "run": run, "note": "ends after the shot that is running now" if running(run) else "nothing is running"}
    return build(project, run, r, apply)


if __name__ == "__main__":
    work(sys.argv[1])
