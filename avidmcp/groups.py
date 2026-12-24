"""group_pair: build in-sync audio group clips for original + instrumental song pairs (W1 + G1).

The 6:22 temp-cue job that started this project. Most pairs do NOT line up by timecode (the pilot show: 7 of
10), so a Source-Timecode group is out of sync for them. Proven path (spike 10, 2026-11-02):

  1. pair_check measures the offset from the audio (READY = strong, consistent match).
  2. For each READY pair: two FRESH subclips (CreateSubClip, no marks) whose heads are the sync point:
     the clip with extra lead-in is trimmed by the offset. Never the masters: the editor's masters carry stray
     Mark INs, and the Group Clips dialog on "Inpoints" aligns IN marks (the 6c group was 989 fr out).
  3. Select the two subclips in Binrunner's own `BR GROUPS <date>` bin, Group Clips (1816), Return.
     The dialog shows no widgets to accessibility, so the sync method is what Avid remembers
     (Inpoints). Step 4 catches it if someone changed it.
  4. Verify by STRUCTURE (pyavb on a temp copy of the bin): the master frame each side plays at group
     t=0 must differ by exactly the measured offset. The first failure stops the run.

Rules: writes only when guard.check_write allows the open project (write_projects list, Idle);
writes only into a bin whose name starts with "BR " that Binrunner created; the source bin is only
ever opened read-only; nothing is deleted or relinked; the receipt names everything that was made.
`apply=False` returns the plan and touches nothing.
"""
import datetime as dt
import os, shutil, subprocess, tempfile, time

from . import project as proj, store, tools
from .guard import check_write, WriteRefused
from .mcapi import MCAPI
from .mobid import same

GROUP_CMD = 1816
BR_PREFIX = "BR "
SUFFIX = ".BRsync"
MAX_RESIDUAL_MS = 15.0     # sub-frame remainder worth flagging (groups are frame-accurate)


class GroupRefused(PermissionError):
    pass


# ---------- live-API helpers ----------
def _busy(c):
    try:
        return c.call("GetAppInfo", {}).get("body", {}).get("app_busy_status", "Idle")
    except Exception:
        return "BLOCKED"


def _wait(c, want_blocked, limit):
    for _ in range(int(limit)):
        time.sleep(1.0)
        b = _busy(c)
        blocked = b in ("BLOCKED", "ModalDialog")
        if blocked == want_blocked:
            return b
    return _busy(c)


def _wait_idle(c, limit=90):
    t0 = time.time(); b = _busy(c)
    while b != "Idle" and time.time() - t0 < limit:
        time.sleep(1.5); b = _busy(c)
    return b


def _windows(c):
    return c.call("GetListOfWindows", {}).get("body", {}).get("windows", [])


def _window_for(c, bin_name):
    wins = [w for w in _windows(c) if w.get("type") in (None, "Bins")]
    hit = [w for w in wins if w.get("name") == bin_name] or [w for w in wins if bin_name in (w.get("name") or "")]
    return hit[0].get("id") if hit else None


def _items(c, bin_path, flag):
    return {m.get("mob_name"): m.get("mob_id") for m in
            c.stream("GetListOfBinItems", {"bin_path": bin_path, "bin_flags": [flag]})}


def _activate_avid():
    """Bring Avid to the front. 2026-12-17: Avid can take over a minute to answer the 'activate'
    Apple event (timed out at 10 s mid-run), while System Events sets frontmost in ~0.1 s. Use
    System Events first; fall back to 'activate' only if that fails, and never raise on a timeout."""
    try:
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to set frontmost of process '
                            '"AvidMediaComposer" to true'], timeout=10, capture_output=True)
        ok = r.returncode == 0
    except subprocess.TimeoutExpired:
        ok = False
    if not ok:
        try:
            subprocess.run(["osascript", "-e", 'tell application "Avid Media Composer" to activate'], timeout=10)
        except subprocess.TimeoutExpired:
            pass   # _fire_group / _dialog_key check the real state (frontmost, dialog up) and retry
    time.sleep(1.0)


def _key(name):
    s = {"return": "keystroke return", "escape": "key code 53"}[name]
    _osa(f'tell application "System Events" to {s}')


NO_CONTROL = ("macOS does not let this app press Return in Avid's Group Clips dialog. Look for a macOS pop-up that asks, or "
              "allow the app that runs Binrunner in System Settings > Privacy & Security, under Automation (System Events) and "
              "under Accessibility")


def _osa(script):
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        raise GroupRefused(NO_CONTROL)
    if r.returncode and ("-1743" in r.stderr or "-25211" in r.stderr or "not allowed" in r.stderr or "Not authorized" in r.stderr):
        raise GroupRefused(NO_CONTROL)
    return (r.stdout or "").strip()


def _frontmost():
    return _osa('tell application "System Events" to get name of first process whose frontmost is true')


DIALOG = "Group Clips"


def _dialog_up():
    """The Group Clips dialog as macOS sees it (independent of the API being blocked)."""
    return DIALOG in _osa('tell application "System Events" to tell process "AvidMediaComposer" to get name of every window')


def _dialog_key(name, tries=3):
    """Send Return/Escape to the Group Clips dialog. 2026-11-03 lesson: the keystroke only lands when
    Avid is frontmost AND the dialog is the key window, so raise it first; verify it went away."""
    for _ in range(tries):
        _activate_avid()
        _osa(f'tell application "System Events" to tell process "AvidMediaComposer" to perform action "AXRaise" of window "{DIALOG}"')
        time.sleep(0.5)
        _key(name)
        time.sleep(2.0)
        if not _dialog_up():
            return True
    return not _dialog_up()


def _clear_dialog(rc):
    """A dialog that opened late must not be left blocking Avid (and the API) for the editor."""
    try:
        if _dialog_up():
            rc["notes"].append("a Group Clips dialog was still up after the run; cancelled it" if _dialog_key("escape")
                               else "a Group Clips dialog is STILL UP and could not be cancelled - press Escape in Avid")
    except GroupRefused:
        rc["notes"].append("macOS did not let Binrunner look for an open Group Clips dialog: check Avid")


def _fire_group(c, dest, mob_ids, win):
    """Select the pair, make the bin active, Group Clips. Returns True once the dialog is up.
    DoCommand no-ops silently unless Avid is frontmost with the bin active, so check focus and retry once."""
    for attempt in range(2):
        _activate_avid()
        if _frontmost() != "AvidMediaComposer":
            time.sleep(1.0); _activate_avid()
        c.call("SelectMobsInBin", {"bin_path": dest, "mob_ids": mob_ids, "add_to_selection": False})
        c.call("MakeActiveWindow", {"window_id": win}); time.sleep(0.5)
        try:
            c.call("DoCommand", {"commandId": GROUP_CMD, "windowId": win})
        except Exception:
            pass   # the call can time out when the dialog opens synchronously; the checks below decide
        t0 = time.time()
        while time.time() - t0 < 15:
            time.sleep(1.0)
            if _dialog_up() or _busy(c) in ("BLOCKED", "ModalDialog"):
                return True
    return False


# ---------- pyavb structure ----------
def _walk(comp, pos=0, depth=0):
    """Every component under a track component, with its position in the parent timeline."""
    if comp is None or depth > 20 or isinstance(comp, int):
        return
    name = type(comp).__name__
    pd = getattr(comp, "property_data", {}) or {}
    rec = {"type": name, "pos": pos, "length": getattr(comp, "length", pd.get("length"))}
    if name == "SourceClip":
        rec.update(mob_id=str(getattr(comp, "mob_id", pd.get("mob_id"))),
                   start_time=getattr(comp, "start_time", pd.get("start_time")) or 0,
                   track_id=getattr(comp, "track_id", pd.get("track_id")) or 1)
    yield rec
    if name == "Sequence":
        p = 0
        for cc in pd.get("components") or []:
            yield from _walk(cc, pos + p, depth + 1)
            p += getattr(cc, "length", 0) or 0
        return
    for key in ("components", "tracks", "input_segments", "alternates"):
        for cc in pd.get(key) or []:
            if type(cc).__name__ == "Track":
                cc = (cc.property_data or {}).get("component")
            yield from _walk(cc, pos, depth + 1)
    for key in ("component", "input_segment"):
        cc = pd.get(key)
        if cc is not None:
            yield from _walk(cc, pos, depth + 1)


def inspect_groups(bin_path, names=None):
    """Describe every group clip in a bin from a private temp copy: for each alternate, the master it
    ends on and the master frame it plays at group time 0. Structure (MC 26.8): group comp (usage 4)
    -> Selector -> SourceClip into an unnamed comp (usage 5) whose per-clip track is
    [Filler(pre), SourceClip, Filler]; a subclip is one more comp hop (usage 2)."""
    import avb
    tmp = tempfile.mkdtemp(prefix="br_groups_")
    cp = shutil.copy2(bin_path, os.path.join(tmp, os.path.basename(bin_path)))
    out = []
    try:
        with avb.open(cp) as f:
            mobs = {str(m.mob_id): m for m in f.content.mobs}
            masters = {str(m.mob_id): m.name for m in f.content.mobs if m.mob_type == "MasterMob"}

            def track_by_index(mob, idx):
                for t in mob.tracks:
                    if (t.property_data or {}).get("index") == idx:
                        return t
                return mob.tracks[0] if mob.tracks else None

            def resolve(mob_id, track_id, start, pos, depth=0):
                m = mobs.get(mob_id)
                if m is None or depth > 8 or m.mob_type == "MasterMob":
                    return mob_id, start, pos
                t = track_by_index(m, track_id)
                scs = [r for r in _walk((t.property_data or {}).get("component"))] if t else []
                scs = [r for r in scs if r["type"] == "SourceClip"]
                if not scs:
                    return mob_id, start, pos
                sc = scs[0]
                return resolve(sc["mob_id"], sc["track_id"], sc["start_time"], pos + (sc["pos"] or 0) - start, depth + 1)

            for gm in f.content.mobs:
                if gm.mob_type != "CompositionMob" or gm.usage_code != 4 or (names and gm.name not in names):
                    continue
                alts = []
                for ti, t in enumerate(gm.tracks):
                    for r in _walk((t.property_data or {}).get("component")):
                        if r["type"] != "SourceClip":
                            continue
                        mid, head, gpos = resolve(r["mob_id"], r["track_id"], r["start_time"], r["pos"] or 0)
                        alts.append({"track": ti, "master": mid, "master_name": masters.get(mid),
                                     "frame_at_t0": head - gpos, "length": r["length"]})
                out.append({"name": gm.name, "mob_id": str(gm.mob_id), "tracks": len(gm.tracks), "alternates": alts})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def group_offset(group, orig_master, inst_master):
    """orig frame minus inst frame at group t=0, or None if the group is not this pair."""
    o = [a for a in group["alternates"] if same(a["master"], orig_master)]
    i = [a for a in group["alternates"] if same(a["master"], inst_master)]
    if not (o and i):
        return None
    return o[0]["frame_at_t0"] - i[0]["frame_at_t0"]


# ---------- plan ----------
def trims_for(offset_s, edit_rate):
    """How many head frames to drop from each side so both heads are the same musical moment.
    pair_check sign: offset_s > 0 -> the ORIGINAL has the extra lead-in."""
    off = round(offset_s * edit_rate)
    return {"offset_frames": off, "orig": max(off, 0), "inst": max(-off, 0),
            "residual_ms": round((offset_s * edit_rate - off) / edit_rate * 1000, 1)}


def plan(project, bin_name="MUSIC", only=None, dest_bin=None):
    """What group_pair would do. R0: reads bins and runs pair_check only."""
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    pc = tools.pair_check(name, bin_name)
    src_bin = proj.resolve_bin(root, bin_name)
    clips = {i["name"]: i for i in tools.read_bin(name, bin_name, kinds=["clip"], limit=10000)["items"]}
    dest_name = dest_bin or f"{BR_PREFIX}GROUPS {dt.datetime.now():%y%m%d}"
    if not dest_name.startswith(BR_PREFIX):
        raise GroupRefused(f"destination bin must start with {BR_PREFIX!r} (Binrunner writes only into its own bins)")
    from .livebins import find_bin
    existing = find_bin(root, dest_name)
    done = inspect_groups(existing) if existing else []
    jobs, skipped = [], []
    for r in pc["results"]:
        o, i = r["original"], r["instrumental"]
        if only and o not in only and i not in only:
            continue
        co, ci = clips.get(o), clips.get(i)
        if r.get("verdict") != "READY":
            skipped.append({"original": o, "instrumental": i, "why": f"{r.get('verdict')}: {'; '.join(r.get('reasons', []))}"}); continue
        if not (co and ci):
            skipped.append({"original": o, "instrumental": i, "why": "clip not found in bin read"}); continue
        er_o, er_i = float(co.get("edit_rate") or 25), float(ci.get("edit_rate") or 25)
        if abs(er_o - er_i) > 1e-6:
            skipped.append({"original": o, "instrumental": i, "why": f"edit rates differ ({er_o} vs {er_i})"}); continue
        tr = trims_for(r["offset_s"], er_o)
        prior = [g for g in done if group_offset(g, co["mob_id"], ci["mob_id"]) is not None]
        if prior:
            skipped.append({"original": o, "instrumental": i, "why": f"already grouped in {dest_name}: {prior[0]['name']}"}); continue
        job = {"original": o, "instrumental": i, "orig_master": co["mob_id"], "inst_master": ci["mob_id"],
               "edit_rate": er_o, "offset_s": r["offset_s"], "ncc": r.get("ncc"), "drift_ms": r.get("drift_ms"),
               "media": r.get("media"), **tr,
               "orig_len": co.get("length"), "inst_len": ci.get("length"),
               # the trim is part of the name: one master may pair with two instrumentals at different offsets
               "subclips": {"orig": o + SUFFIX + (f".h{tr['orig']}" if tr["orig"] else ""),
                            "inst": i + SUFFIX + (f".h{tr['inst']}" if tr["inst"] else "")}, "notes": []}
        if abs(tr["residual_ms"]) > MAX_RESIDUAL_MS:
            job["notes"].append(f"sub-frame remainder {tr['residual_ms']:+.1f} ms (groups are frame-accurate)")
        jobs.append(job)
    return {"project": name, "project_path": root, "source_bin": src_bin, "dest_bin": dest_name, "dest_exists": bool(existing),
            "jobs": jobs, "skipped": skipped, "pairs_checked": pc["pairs"], "seconds": round(time.time() - t0, 1)}


# ---------- apply ----------
def apply(plan_, stop_on_fail=True):
    """Execute a plan against the live duplicate. Returns the receipt."""
    from .livebins import LiveBinError, Session, own_bin
    t0 = time.time()
    receipt = {"project": plan_["project"], "dest_bin": plan_["dest_bin"], "made": [], "failed": [], "skipped": plan_["skipped"],
               "notes": [], "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not plan_["jobs"]:
        receipt["notes"].append("nothing to do"); return receipt
    root, src, dest_name = plan_["project_path"], plan_["source_bin"], plan_["dest_bin"]
    c, groups = MCAPI(timeout=10.0), {}
    try:
        check_write(c, root)
        _dialog_up()                                      # macOS permission: find out before anything is made
        dest, created = own_bin(c, root, dest_name)       # Binrunner's own bin, at the top of the project
        if created:
            receipt["notes"].append(f"created bin {dest_name}")
        receipt["dest_path"] = dest
        with Session(c, root, "group_pair", [src, dest]) as s:
            receipt["backup"] = s.backup
            s.show(dest)
            _build(c, s, plan_, src, dest, dest_name, receipt, stop_on_fail)
            receipt["flushed"] = s.save(dest)
            if not receipt["flushed"]:
                receipt["notes"].append("the bin file did not change after closing the bin; the check below may read an old file")
            groups = {g["name"]: g for g in inspect_groups(dest)}
        receipt["notes"] += s.notes
    except (WriteRefused, LiveBinError) as e:
        if "backup" not in receipt:                       # nothing was made yet
            raise GroupRefused(str(e))
        receipt["notes"].append(f"stopped: {e}")          # what was made stays listed, as not verified
    jobs_by_pair = {(j["original"], j["instrumental"]): j for j in plan_["jobs"]}
    still_ok = []
    for rec in receipt["made"]:
        j = jobs_by_pair[(rec["original"], rec["instrumental"])]
        g = groups.get(rec["group"])
        obs = group_offset(g, j["orig_master"], j["inst_master"]) if g else None
        rec["verified"] = obs == j["offset_frames"]
        rec["observed_offset_frames"] = obs
        if rec["verified"]:
            still_ok.append(rec)
        else:
            rec["status"] = "OUT OF SYNC" if obs is not None else "unverified"
            rec["error"] = (f"group plays orig-inst offset {obs} fr, expected {j['offset_frames']}: the Group Clips dialog is "
                            f"probably not on 'Inpoints'. Delete {rec['group']!r} in Avid, set the dialog to Inpoints, re-run."
                            if obs is not None else "group not found in the bin file")
            receipt["failed"].append(rec)
    receipt["made"] = still_ok
    receipt["lamp"] = "LIT" if receipt["failed"] else "DARK"
    receipt["seconds"] = round(time.time() - t0, 1)
    receipt["summary"] = (f"{len(receipt['made'])} group(s) made and verified in {dest_name}; {len(receipt['failed'])} failed; "
                          f"{len(receipt['skipped'])} skipped")
    store.log_run(store.connect(), "group_pair", plan_["project"], t0, not receipt["failed"], receipt["summary"], receipt)
    return receipt


def _build(c, s, plan_, src, dest, dest_name, receipt, stop_on_fail):
    """The live part of apply(), inside its Session: subclips, then one group per pair, into `receipt`."""
    s.open(dest)
    win = _window_for(c, dest_name)
    s.open(src, read_only=True)
    try:
        masters = _items(c, src, "masterClips")
        have_subs = _items(c, dest, "subclips")
        for job in plan_["jobs"]:
            rec = {k: job[k] for k in ("original", "instrumental", "offset_s", "offset_frames", "residual_ms", "ncc", "media")}
            rec["subclips"], rec["notes"] = {}, list(job["notes"])
            try:
                # 1. subclips (heads = sync point), reuse if a previous run left them
                for role, cname in (("orig", job["original"]), ("inst", job["instrumental"])):
                    sub_name = job["subclips"][role]
                    if sub_name in have_subs:
                        rec["subclips"][role] = {"name": sub_name, "mob_id": have_subs[sub_name], "reused": True}; continue
                    mid = masters.get(cname)
                    if not mid:
                        raise RuntimeError(f"{cname!r} not listed in the open source bin")
                    length = job["orig_len"] if role == "orig" else job["inst_len"]
                    body = {"destination_bin_path": dest, "mob_id": mid, "use_clip_bounds": False, "use_marks_bounds": False,
                            "head_frame": job[role], "end_frame": int(length) - 1, "retain_marks": False, "retain_markers": False,
                            "create_new_sequence": False, "enabled_tracks_only": False, "clip_name": sub_name}
                    r = s.change("CreateSubClip", body, sub_name).get("body", {})
                    if not r.get("mob_id"):
                        raise RuntimeError(f"CreateSubClip returned no mob for {sub_name!r}")
                    rec["subclips"][role] = {"name": r.get("clip_name") or sub_name, "mob_id": r["mob_id"], "head_frame": job[role]}
                    have_subs[sub_name] = r["mob_id"]
                # 2. group: select both, make the bin active, Group Clips, Return
                before = set(_items(c, dest, "groups"))
                s.check()
                s.record("Group Clips", list(rec["subclips"].values()), "asked")
                if not _fire_group(c, dest, [rec["subclips"]["orig"]["mob_id"], rec["subclips"]["inst"]["mob_id"]], win):
                    raise RuntimeError("Group Clips dialog did not open after two tries (Avid not frontmost?); nothing grouped")
                if not _dialog_key("return"):
                    _dialog_key("escape")
                    raise RuntimeError("dialog did not close on Return; cancelled")
                _wait(c, False, 20)
                _wait_idle(c)
                time.sleep(1.0)
                new = [g for g in _items(c, dest, "groups") if g not in before]
                if not new:
                    raise RuntimeError("no new group appeared after Group Clips")
                rec["group"] = new[0]
                rec["status"] = "made"
                receipt["made"].append(rec)
            except Exception as e:
                rec["status"] = "failed"; rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                receipt["failed"].append(rec)
                if stop_on_fail:
                    receipt["notes"].append("stopped at the first failure"); break
    finally:
        _clear_dialog(receipt)
        _wait(c, False, 15)


def group_pair(project, bin_name="MUSIC", only=None, dest_bin=None, apply_=False):
    p = plan(project, bin_name, only, dest_bin)
    if not apply_:
        p["mode"] = "plan only (apply=true to build)"
        return p
    from . import confirm, writer
    from .livebins import planned
    changed = confirm.changed_since_yes("group_pair", project, p)
    if changed:
        return {**p, "refused": changed, "failed": True}
    try:
        with writer.job("group_pair", p.get("project")):
            with planned(p, lambda: plan(project, bin_name, only, dest_bin)):
                return apply(p)
    except (GroupRefused, writer.WriterBusy) as e:
        return {**p, "refused": str(e), "failed": True}
