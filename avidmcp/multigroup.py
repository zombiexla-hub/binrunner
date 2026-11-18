"""group_angles (Phase 3, Lead AE, W1/G1): multicam-style group clips for 2+ angles of one moment.

Generalises group_pair (2 songs) to N camera angles. Camera timecodes rarely agree (phones, Zoom, prosumer
cams), so a Source-Timecode group is out of sync; this syncs from the AUDIO:
  1. plan   setups = angles that belong together (by clip-name prefix 'SETUP_X', or listed). The first angle is
            the reference; every other angle is measured against it with pairs.check_pair (global xcorr +
            3-window drift check). One weak/inconsistent angle sends the whole setup to REVIEW (never guessed).
  2. heads  angle i starts s_i frames after the reference in the shared moment; each angle's subclip drops
            head_i = max(s) - s_i frames so every head is the same instant; then Group Clips on Inpoints.
  3. apply  (sandbox only, Avid Idle, one writer at a time) fresh subclips into Binrunner's own 'BR GROUPS'
            bin, select the N, Group Clips, Return; the source bin is only opened read-only.
  4. verify by STRUCTURE (pyavb on a copy): for every angle, the master frame at group t=0 must be its head.
"""
import datetime as dt, glob, os, re, time

from . import binread, project as proj, store
from .groups import (BR_PREFIX, GroupRefused, _items, _fire_group, _dialog_key, _dialog_up, _wait, _wait_idle,
                     _window_for, inspect_groups)
from .guard import check_write, WriteRefused
from .mcapi import MCAPI
from .mobid import same
from .pairs import check_pair

SUFFIX = ".BRgrp"
SETUP_RX = re.compile(r"^(?P<setup>.+?)[_\s-](?P<angle>[A-Za-z0-9]{1,3})$")


def setups_by_prefix(names):
    """['X_01_A','X_01_B','Y_A'] -> {'X_01': ['X_01_A','X_01_B']}; singles dropped; angle order = name order."""
    g = {}
    for n in sorted(names):
        m = SETUP_RX.match(re.sub(r"\.(mov|mxf|mp4|wav)$", "", n, flags=re.I))
        if m:
            g.setdefault(m.group("setup"), []).append(n)
    return {k: v for k, v in g.items() if len(v) >= 2}


def heads_for(offsets):
    """offsets[i] = frames angle i starts AFTER the reference (ref = 0) -> head trim per angle."""
    top = max(offsets)
    return [top - o for o in offsets]


def _linked(item):
    return next((m["path"] for m in item.media or [] if m.get("kind") == "linked" and m.get("path")), None)


def plan(project, bin_name, setups=None, dest_bin=None):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    src = proj.resolve_bin(root, bin_name)
    clips = {i.name: i for i in binread.read_bin(src, with_media=True).items if i.kind == "clip"}
    if setups is None:
        setups = setups_by_prefix(list(clips))
    elif isinstance(setups, list):
        setups = {s["name"]: s["angles"] for s in setups}
    dest_name = dest_bin or f"{BR_PREFIX}GROUPS {dt.datetime.now():%y%m%d}"
    if not dest_name.startswith(BR_PREFIX):
        raise GroupRefused(f"destination bin must start with {BR_PREFIX!r}")
    jobs, skipped = [], []
    for setup, angles in sorted(setups.items()):
        miss = [a for a in angles if a not in clips]
        if miss:
            skipped.append({"setup": setup, "why": f"not in {bin_name}: {miss}"}); continue
        items = [clips[a] for a in angles]
        rates = {float(i.edit_rate or 25) for i in items}
        if len(rates) > 1:
            skipped.append({"setup": setup, "why": f"edit rates differ {sorted(rates)}"}); continue
        rate = rates.pop()
        paths_ = [_linked(i) for i in items]
        if not all(p and os.path.exists(p) for p in paths_):
            skipped.append({"setup": setup, "why": "an angle has no linked local file to measure"}); continue
        offs, checks, bad = [0], [], []
        for a, p in zip(angles[1:], paths_[1:]):
            r = check_pair(paths_[0], p, rate)
            checks.append({"angle": a, **{k: r[k] for k in ("verdict", "offset_frames", "ncc", "drift_ms", "reasons")}})
            if r["verdict"] != "READY":
                bad.append(f"{a}: {'; '.join(r['reasons'])}")
            offs.append(int(round(r["offset_frames"])))
        if bad:
            skipped.append({"setup": setup, "why": "REVIEW (sync not confident): " + " | ".join(bad), "checks": checks}); continue
        heads = heads_for(offs)
        lens = [int(i.length) for i in items]
        if min(l - h for l, h in zip(lens, heads)) < rate * 2:
            skipped.append({"setup": setup, "why": "under 2 s of common material after syncing", "checks": checks}); continue
        jobs.append({"setup": setup, "angles": angles, "masters": [i.mob_id for i in items], "offsets": offs, "heads": heads,
                     "lengths": lens, "edit_rate": rate, "checks": checks,
                     "subclips": [f"{a}{SUFFIX}.h{h}" for a, h in zip(angles, heads)]})
    return {"project": name, "source_bin": src, "dest_bin": dest_name, "jobs": jobs, "skipped": skipped,
            "seconds": round(time.time() - t0, 1)}


def verify_group(g, masters, heads):
    """Every angle's master frame at group t=0 equals its head trim. -> (ok, observed heads or None)."""
    obs = []
    for m in masters:
        a = [x for x in g["alternates"] if same(x["master"], m)]
        if not a:
            return False, None
        obs.append(a[0]["frame_at_t0"])
    return obs == heads, obs


def apply(plan_, stop_on_fail=True):
    t0 = time.time()
    c = MCAPI(timeout=10.0)
    try:
        pp = check_write(c)
    except WriteRefused as e:
        raise GroupRefused(str(e))
    if os.path.basename(os.path.normpath(pp)) != plan_["project"]:
        raise GroupRefused(f"open project is not {plan_['project']!r}")
    rc = {"project": plan_["project"], "dest_bin": plan_["dest_bin"], "made": [], "failed": [], "skipped": plan_["skipped"],
          "notes": [], "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not plan_["jobs"]:
        rc["notes"].append("nothing to do"); return rc
    src, dest_name = plan_["source_bin"], plan_["dest_bin"]
    hits = glob.glob(os.path.join(pp, "**", dest_name + ".avb"), recursive=True)
    if not hits:
        c.call("CreateBin", {"folder_path": "", "bin_name": dest_name, "option": "FloatBin"}); time.sleep(2.0)
        hits = glob.glob(os.path.join(pp, "**", dest_name + ".avb"), recursive=True)
        if not hits:
            raise GroupRefused(f"CreateBin {dest_name!r} produced no .avb")
    dest = hits[0]
    rc["dest_path"] = dest
    if not _window_for(c, dest_name):
        c.call("OpenBin", {"bin_path": dest, "read_only": False}); time.sleep(2.0)
    win = _window_for(c, dest_name)
    src_open = bool(_window_for(c, os.path.splitext(os.path.basename(src))[0]))
    if not src_open:
        c.call("OpenBin", {"bin_path": src, "read_only": True}); time.sleep(2.0)
    try:
        masters = _items(c, src, "masterClips")
        have = _items(c, dest, "subclips")
        for job in plan_["jobs"]:
            rec = {"setup": job["setup"], "angles": job["angles"], "offsets": job["offsets"], "heads": job["heads"], "subclips": []}
            try:
                for a, sub, h, ln in zip(job["angles"], job["subclips"], job["heads"], job["lengths"]):
                    if sub in have:
                        rec["subclips"].append({"name": sub, "mob_id": have[sub], "reused": True}); continue
                    mid = masters.get(a)
                    if not mid:
                        raise RuntimeError(f"{a!r} not listed in the open source bin")
                    r = c.call("CreateSubClip", {"destination_bin_path": dest, "mob_id": mid, "use_clip_bounds": False,
                                                 "use_marks_bounds": False, "head_frame": h, "end_frame": ln - 1,
                                                 "retain_marks": False, "retain_markers": False, "create_new_sequence": False,
                                                 "enabled_tracks_only": False, "clip_name": sub}).get("body", {})
                    if not r.get("mob_id"):
                        raise RuntimeError(f"CreateSubClip returned no mob for {sub!r}")
                    rec["subclips"].append({"name": r.get("clip_name") or sub, "mob_id": r["mob_id"], "head_frame": h})
                    have[sub] = r["mob_id"]
                    time.sleep(0.6)
                before = set(_items(c, dest, "groups"))
                if not _fire_group(c, dest, [s["mob_id"] for s in rec["subclips"]], win):
                    raise RuntimeError("Group Clips dialog did not open after two tries; nothing grouped")
                if not _dialog_key("return"):
                    _dialog_key("escape")
                    raise RuntimeError("dialog did not close on Return; cancelled")
                _wait(c, False, 20); _wait_idle(c); time.sleep(1.0)
                new = [g for g in _items(c, dest, "groups") if g not in before]
                if not new:
                    raise RuntimeError("no new group appeared after Group Clips")
                rec["group"] = new[0]
                rc["made"].append(rec)
            except Exception as e:
                rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                rc["failed"].append(rec)
                if stop_on_fail:
                    rc["notes"].append("stopped at the first failure"); break
    finally:
        if _dialog_up():
            rc["notes"].append("a Group Clips dialog was still up; cancelled it" if _dialog_key("escape")
                               else "a Group Clips dialog is STILL UP - press Escape in Avid")
        _wait(c, False, 15)
        if not src_open:
            try:
                c.call("CloseBin", {"bin_path": src})
            except Exception as e:
                rc["notes"].append(f"close source bin: {type(e).__name__}")
    mt0 = os.path.getmtime(dest)
    try:
        c.call("CloseBin", {"bin_path": dest}); time.sleep(2.5)
        c.call("OpenBin", {"bin_path": dest, "read_only": False}); time.sleep(2.0)
    except Exception as e:
        rc["notes"].append(f"flush: {type(e).__name__}")
    rc["flushed"] = os.path.getmtime(dest) != mt0
    groups = {g["name"]: g for g in inspect_groups(dest)}
    jobs = {j["setup"]: j for j in plan_["jobs"]}
    ok_ = []
    for rec in rc["made"]:
        j, g = jobs[rec["setup"]], groups.get(rec["group"])
        okv, obs = verify_group(g, j["masters"], j["heads"]) if g else (False, None)
        rec["observed_heads"], rec["verified"] = obs, okv
        if okv:
            ok_.append(rec)
        else:
            rec["error"] = (f"group heads {obs} != planned {j['heads']} (dialog not on Inpoints?)" if obs
                            else "group not found in the bin file / an angle is missing from it")
            rc["failed"].append(rec)
    rc["made"] = ok_
    rc["lamp"] = "LIT" if rc["failed"] else "DARK"
    rc["seconds"] = round(time.time() - t0, 1)
    rc["summary"] = f"{len(ok_)} group(s) made and verified in {dest_name}; {len(rc['failed'])} failed; {len(rc['skipped'])} skipped"
    store.log_run(store.connect(), "group_angles", plan_["project"], t0, not rc["failed"], rc["summary"], rc)
    return rc


def group_angles(project, bin_name, setups=None, dest_bin=None, apply_=False):
    p = plan(project, bin_name, setups, dest_bin)
    if not apply_:
        return {**p, "mode": "plan only (apply=true to build)"}
    from . import writer
    try:
        with writer.job("group_angles", p["project"]):
            return apply(p)
    except writer.WriterBusy as e:
        return {**p, "refused": str(e), "failed": True}


def link_media(project, files, bin_name=None, apply_=False):
    """AMA-link local media files into Binrunner's own bin (sandbox only). Never the NAS; never copies media."""
    from . import paths, writer
    root = proj.find_project(project)
    name = os.path.basename(root)
    bin_name = bin_name or f"{BR_PREFIX}MEDIA {dt.datetime.now():%y%m%d}"
    if not bin_name.startswith(BR_PREFIX):
        raise GroupRefused(f"bin must start with {BR_PREFIX!r}")
    bad = [f for f in files if paths.is_denied(f) or paths.on_network(f) or not os.path.exists(f)]
    todo = [f for f in files if f not in bad]
    if not apply_:
        return {"project": name, "bin": bin_name, "files": len(todo), "refused": bad, "mode": "plan only"}
    c = MCAPI(timeout=30.0)
    try:
        pp = check_write(c)
    except WriteRefused as e:
        return {"project": name, "ok": False, "refused": str(e)}
    with writer.job("link_media", name):
        hits = glob.glob(os.path.join(pp, "**", bin_name + ".avb"), recursive=True)
        if not hits:
            c.call("CreateBin", {"folder_path": "", "bin_name": bin_name, "option": "FloatBin"}); time.sleep(2.0)
            hits = glob.glob(os.path.join(pp, "**", bin_name + ".avb"), recursive=True)
        if not hits:
            return {"project": name, "ok": False, "refused": f"CreateBin {bin_name!r} produced no .avb"}
        dest = hits[0]
        if not _window_for(c, bin_name):
            c.call("OpenBin", {"bin_path": dest, "read_only": False}); time.sleep(2.0)
        have = set(_items(c, dest, "masterClips"))
        linked, failed = [], []
        for f in todo:
            stem = os.path.splitext(os.path.basename(f))[0]
            if stem in have or os.path.basename(f) in have:
                linked.append({"file": f, "reused": True}); continue
            try:
                r = c.call("LinkFile", {"file_path": f, "destination_bin": dest})
                mid = (r.get("body") or {}).get("mob_id")
                (linked if mid else failed).append({"file": f, "mob_id": mid, "status": (r.get("header") or {}).get("status")})
            except Exception as e:
                failed.append({"file": f, "error": f"{type(e).__name__}: {str(e)[:160]}"})
            time.sleep(0.3)
        mt0 = os.path.getmtime(dest)
        c.call("CloseBin", {"bin_path": dest}); time.sleep(2.0)
        c.call("OpenBin", {"bin_path": dest, "read_only": False}); time.sleep(1.5)
    names = {i.name for i in binread.read_bin(dest, with_media=False).items if i.kind == "clip"}
    return {"project": name, "bin": bin_name, "bin_path": dest, "linked": len(linked), "failed": failed, "refused": bad,
            "clips_in_bin": len(names), "flushed": os.path.getmtime(dest) != mt0, "ok": not failed and not bad}
