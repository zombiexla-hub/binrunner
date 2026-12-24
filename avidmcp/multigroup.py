"""group_angles (Phase 3, Lead AE, W1/G1): multicam-style group clips for 2+ angles of one moment.

Generalises group_pair (2 songs) to N camera angles. Camera timecodes rarely agree (phones, Zoom, prosumer
cams), so a Source-Timecode group is out of sync; this syncs from the AUDIO:
  1. plan   setups = angles that belong together (by clip-name prefix 'SETUP_X', or listed). The first angle is
            the reference; every other angle is measured against it with pairs.check_pair (global xcorr +
            3-window drift check). One weak/inconsistent angle sends the whole setup to REVIEW (never guessed).
  2. heads  angle i starts s_i frames after the reference in the shared moment; each angle's subclip drops
            head_i = max(s) - s_i frames so every head is the same instant; then Group Clips on Inpoints.
  3. apply  (duplicate project only, Avid Idle, one writer at a time) fresh subclips into Binrunner's own 'BR GROUPS'
            bin, select the N, Group Clips, Return; the source bin is only opened read-only.
  4. verify by STRUCTURE (pyavb on a copy): for every angle, the master frame at group t=0 must be its head.
"""
import datetime as dt, os, re, time

from . import binread, project as proj, store
from .groups import (BR_PREFIX, GroupRefused, _items, _fire_group, _dialog_key, _dialog_up, _clear_dialog, _wait, _wait_idle,
                     _window_for, inspect_groups)
from .guard import check_write, WriteRefused
from .livebins import LiveBinError, Session, own_bin, planned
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
    return {"project": name, "project_path": root, "source_bin": src, "dest_bin": dest_name, "jobs": jobs, "skipped": skipped,
            "seconds": round(time.time() - t0, 1)}


def verify_group(g, masters, heads):
    """Every angle's master frame at group t=0 equals its head trim, on every track, and the group holds no other
    clip. -> (ok, observed heads or None)."""
    obs = []
    if any(not any(same(x["master"], m) for m in masters) for x in g["alternates"]):
        return False, None
    for m in masters:
        a = [x for x in g["alternates"] if same(x["master"], m)]
        if not a:
            return False, None
        heads_ = [x["frame_at_t0"] for x in a if x["frame_at_t0"] is not None]
        want = heads[len(obs)] if len(obs) < len(heads) else None
        obs.append(next((h for h in heads_ if h != want), heads_[0] if heads_ else None))
    return obs == heads, obs


def apply(plan_, stop_on_fail=True):
    t0 = time.time()
    rc = {"project": plan_["project"], "dest_bin": plan_["dest_bin"], "made": [], "failed": [], "skipped": plan_["skipped"],
          "notes": [], "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not plan_["jobs"]:
        rc["notes"].append("nothing to do"); return rc
    root, src, dest_name = plan_["project_path"], plan_["source_bin"], plan_["dest_bin"]
    c, groups = MCAPI(timeout=10.0), {}
    try:
        check_write(c, root)
        _dialog_up()                                      # macOS permission: find out before anything is made
        dest, _ = own_bin(c, root, dest_name)
        rc["dest_path"] = dest
        with Session(c, root, "group_angles", [src, dest]) as s:
            rc["backup"] = s.backup
            s.show(dest)
            _build(c, s, plan_, src, dest, dest_name, rc, stop_on_fail)
            rc["flushed"] = s.save(dest)
            groups = {g["name"]: g for g in inspect_groups(dest)}
        rc["notes"] += s.notes
    except (WriteRefused, LiveBinError) as e:
        if "backup" not in rc:
            raise GroupRefused(str(e))
        rc["notes"].append(f"stopped: {e}")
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
                            else "group not found in the bin file, or its angles are not the planned ones")
            rc["failed"].append(rec)
    rc["made"] = ok_
    rc["lamp"] = "LIT" if rc["failed"] else "DARK"
    rc["seconds"] = round(time.time() - t0, 1)
    rc["summary"] = f"{len(ok_)} group(s) made and verified in {dest_name}; {len(rc['failed'])} failed; {len(rc['skipped'])} skipped"
    store.log_run(store.connect(), "group_angles", plan_["project"], t0, not rc["failed"], rc["summary"], rc)
    return rc


def _build(c, s, plan_, src, dest, dest_name, rc, stop_on_fail):
    """The live part of apply(), inside its Session: subclips, then one group per setup, into `rc`."""
    s.open(dest)
    win = _window_for(c, dest_name)
    s.open(src, read_only=True)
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
                    r = s.change("CreateSubClip", {"destination_bin_path": dest, "mob_id": mid, "use_clip_bounds": False,
                                                 "use_marks_bounds": False, "head_frame": h, "end_frame": ln - 1,
                                                 "retain_marks": False, "retain_markers": False, "create_new_sequence": False,
                                                 "enabled_tracks_only": False, "clip_name": sub}, sub).get("body", {})
                    if not r.get("mob_id"):
                        raise RuntimeError(f"CreateSubClip returned no mob for {sub!r}")
                    rec["subclips"].append({"name": r.get("clip_name") or sub, "mob_id": r["mob_id"], "head_frame": h})
                    have[sub] = r["mob_id"]
                before = set(_items(c, dest, "groups"))
                s.check()
                s.record("Group Clips", rec["subclips"], "asked")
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
        _clear_dialog(rc)
        _wait(c, False, 15)


def group_angles(project, bin_name, setups=None, dest_bin=None, apply_=False):
    p = plan(project, bin_name, setups, dest_bin)
    if not apply_:
        return {**p, "mode": "plan only (apply=true to build)"}
    from . import confirm, writer
    changed = confirm.changed_since_yes("group_angles", project, p)
    if changed:
        return {**p, "refused": changed, "failed": True}
    try:
        with writer.job("group_angles", p["project"]):
            with planned(p, lambda: plan(project, bin_name, setups, dest_bin)):
                return apply(p)
    except (GroupRefused, writer.WriterBusy) as e:
        return {**p, "refused": str(e), "failed": True}


def link_media(project, files, bin_name=None, apply_=False):
    """AMA-link local media files into Binrunner's own bin (duplicate project only). Never the NAS; never copies media."""
    from . import paths, writer
    root = proj.find_project(project)
    name = os.path.basename(root)
    bin_name = bin_name or f"{BR_PREFIX}MEDIA {dt.datetime.now():%y%m%d}"
    if not bin_name.startswith(BR_PREFIX):
        raise GroupRefused(f"bin must start with {BR_PREFIX!r}")
    bad = [f for f in files if paths.is_denied(f) or paths.on_network(f) or not os.path.exists(f)]
    todo = [f for f in files if f not in bad]
    p = {"project": name, "bin": bin_name, "files": len(todo), "paths": todo, "refused": bad}
    if not apply_:
        return {**p, "mode": "plan only"}
    from . import confirm
    changed = confirm.changed_since_yes("link_media", project, p)
    if changed:
        return {"project": name, "ok": False, "refused": changed}
    real = lambda f: os.path.realpath(f)

    def in_bin(path):                       # by the file each clip points at: two files may share a name
        s = binread.read_bin(path, with_media=True)
        if s.error:
            raise LiveBinError(f"cannot read {bin_name}: {s.error}")
        return {real(m["path"]) for i in s.items if i.kind == "clip" for m in i.media or [] if m.get("path")}
    linked, failed, out = [], [], {"project": name, "bin": bin_name, "refused": bad}
    try:
        with writer.job("link_media", name):
            c = MCAPI(timeout=30.0)
            check_write(c, root)
            dest, _ = own_bin(c, root, bin_name)
            with Session(c, root, "link_media", [dest], steady=True) as s:
                s.show(dest)
                have = in_bin(dest)
                s.open(dest)
                for f in todo:
                    if real(f) in have:
                        linked.append({"file": f, "reused": True}); continue
                    try:
                        r = s.change("LinkFile", {"file_path": f, "destination_bin": dest}, f)
                        mid = (r.get("body") or {}).get("mob_id")
                        (linked if mid else failed).append({"file": f, "mob_id": mid, "status": (r.get("header") or {}).get("status")})
                    except Exception as e:
                        failed.append({"file": f, "error": f"{type(e).__name__}: {str(e)[:160]}"})
                new = [x for x in linked if not x.get("reused")]
                out["flushed"] = s.save(dest, wait=bool(new))
                there = in_bin(dest)
                for x in [x for x in new if real(x["file"]) not in there]:
                    linked.remove(x)
                    failed.append({**x, "error": "Avid answered, but the saved bin holds no clip for this file"})
            out.update(bin_path=dest, backup=s.backup, notes=s.notes)
    except (WriteRefused, LiveBinError, writer.WriterBusy) as e:
        return {**out, "ok": False, "refused": str(e), "linked": len(linked), "failed": failed}
    return {**out, "linked": len(linked), "failed": failed, "ok": not failed and not bad}
