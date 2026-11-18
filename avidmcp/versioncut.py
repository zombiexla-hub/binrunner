"""version_cut (Phase 2, Day AE, class W1/G1): keep only the live cut in CURRENT CUT; superseded versions go to
OLD CUTS (the editor's habit, and the bible's current_cut_max_sequences).

the editor 2026-11-05: "copy, verify, then remove". Avid's API has no delete, but it has MoveBinItems — Avid's own
move: the SAME sequence (same mob id) changes bin, nothing is duplicated or deleted. That is stricter than
copy+delete, so version_cut uses it and verifies from the bin FILES afterwards:
  * every moved sequence is in OLD CUTS with the same mob id and the same media references, and
  * it is gone from CURRENT CUT, and the kept cut is still there, untouched.
Undo (in the receipt): MoveBinItems back from OLD CUTS to CURRENT CUT with the same mob ids.

Safety: sandbox allow-list + Idle (guard.check_write), one writer at a time (writer.job), the bins it
opened are closed again, the plan is shown first (apply=false).
"""
import datetime as dt, os, time

from . import binread, bible as biblemod, project as proj, store
from .guard import check_write, WriteRefused
from .mobid import api_id, norm_id


class CutRefused(PermissionError):
    pass


def _bins(name):
    b = (biblemod.load(name) or {}).get("bins") or {}
    cur, old = b.get("current_cut_bin"), b.get("old_cuts_bin")
    if not cur or not old:
        raise CutRefused("the bible needs bins.current_cut_bin and bins.old_cuts_bin")
    return cur, old, int(b.get("current_cut_max_sequences") or 1)


def choose(sequences, max_keep=1, keep=None):
    """Which sequences stay (newest by last-modified, or the named one) and which move."""
    seqs = sorted(sequences, key=lambda s: s["modified"] or "", reverse=True)
    if keep:
        named = [s for s in seqs if s["name"] == keep]
        if not named:
            raise CutRefused(f"no sequence named {keep!r} in CURRENT CUT")
        stay = named + [s for s in seqs if s["name"] != keep][:max(0, max_keep - 1)]
    else:
        stay = seqs[:max_keep]
    ids = {s["mob_id"] for s in stay}
    return stay, [s for s in seqs if s["mob_id"] not in ids]


def _snap(path):
    s = binread.read_bin(path, with_media=False, with_refs=True)
    if s.error:
        raise CutRefused(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): {"name": i.name, "mob_id": i.mob_id, "modified": i.modified, "refs": sorted(i.refs),
                                "kind": i.kind} for i in s.items}


def plan(project, keep=None):
    root = proj.find_project(project)
    name = os.path.basename(root)
    cur, old, max_keep = _bins(name)
    cur_p, old_p = proj.resolve_bin(root, cur), proj.resolve_bin(root, old)
    snap = _snap(cur_p)
    seqs = [v for v in snap.values() if v["kind"] == "sequence"]
    stay, move = choose(seqs, max_keep, keep)
    return {"project": name, "current_cut": cur_p, "old_cuts": old_p, "max_keep": max_keep,
            "keep": [s["name"] for s in stay], "move": [{"name": s["name"], "mob_id": s["mob_id"], "refs": len(s["refs"])}
                                                        for s in move],
            "_move_full": move, "_stay_full": stay}


def verify(plan_, cur_after, old_after):
    """Pure check on two bin snapshots ({norm id: item}). Returns (ok, problems)."""
    bad = []
    for s in plan_["_move_full"]:
        k = norm_id(s["mob_id"])
        if k in cur_after:
            bad.append(f"{s['name']} is still in CURRENT CUT")
        o = old_after.get(k)
        if not o:
            bad.append(f"{s['name']} is NOT in OLD CUTS")
        elif o["refs"] != s["refs"]:
            bad.append(f"{s['name']} arrived in OLD CUTS with different media references")
    for s in plan_["_stay_full"]:
        k = norm_id(s["mob_id"])
        if k not in cur_after or cur_after[k]["refs"] != s["refs"]:
            bad.append(f"the live cut {s['name']} changed or left CURRENT CUT")
    return not bad, bad


def apply(plan_):
    from .mcapi import MCAPI
    from . import writer
    t0 = time.time()
    receipt = {"project": plan_["project"], "kept": plan_["keep"], "moved": [], "notes": [],
               "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not plan_["move"]:
        receipt.update(ok=True, summary="CURRENT CUT already holds only the live cut; nothing to move")
        return receipt
    c = MCAPI(timeout=10.0)
    try:
        proj_path = check_write(c)
    except WriteRefused as e:
        raise CutRefused(str(e))
    if os.path.basename(os.path.normpath(proj_path)) != plan_["project"]:
        raise CutRefused(f"open project is not {plan_['project']!r}")
    cur, old = plan_["current_cut"], plan_["old_cuts"]
    # belt and braces: copy both bin files off to Binrunner's own backups before Avid touches them
    import shutil
    bk = os.path.expanduser(f"~/.binrunner/backups/version_cut/{dt.datetime.now():%y%m%d-%H%M%S}")
    os.makedirs(bk, exist_ok=True)
    for p in (cur, old):
        shutil.copy2(p, os.path.join(bk, os.path.basename(p)))
    receipt["backup"] = bk
    with writer.job("version_cut", plan_["project"]) as j:
        opened = []
        wins = {w.get("name") for w in c.call("GetListOfWindows", {}).get("body", {}).get("windows", [])}
        for p in (cur, old):
            if os.path.splitext(os.path.basename(p))[0] not in wins:
                c.call("OpenBin", {"bin_path": p, "read_only": False}); time.sleep(2.0); opened.append(p)
        j.step("move")
        ids = [api_id(s["mob_id"]) for s in plan_["_move_full"]]
        mt = {p: os.path.getmtime(p) for p in (cur, old)}
        try:
            r = c.call("MoveBinItems", {"source_bin_path": cur, "destination_bin_path": old, "mob_id": ids})
            receipt["api"] = r.get("header", {}).get("status") or r.get("body")
        except Exception as e:
            receipt.update(ok=False, error=f"MoveBinItems failed: {type(e).__name__}: {str(e)[:200]}")
            return receipt
        time.sleep(1.5)
        j.step("flush")   # close/reopen = Avid writes both bins to disk; then read the FILES, not the API
        for p in (cur, old):
            try:
                c.call("CloseBin", {"bin_path": p}); time.sleep(2.0)
                if p not in opened:
                    c.call("OpenBin", {"bin_path": p, "read_only": False}); time.sleep(1.5)
            except Exception as e:
                receipt["notes"].append(f"flush {os.path.basename(p)}: {type(e).__name__}")
        receipt["flushed"] = all(os.path.getmtime(p) != mt[p] for p in (cur, old))
        j.step("verify")
        ok, bad = verify(plan_, _snap(cur), _snap(old))
    receipt.update(ok=ok and receipt["flushed"], problems=bad, moved=[s["name"] for s in plan_["_move_full"]],
                   undo={"tool": "MoveBinItems", "source_bin_path": old, "destination_bin_path": cur, "mob_id": ids},
                   seconds=round(time.time() - t0, 1))
    if not receipt["flushed"]:
        receipt["notes"].append("a bin did not change on disk after close; verification may have read a stale file")
    receipt["summary"] = (f"moved {len(ids)} superseded cut(s) to OLD CUTS, kept {', '.join(plan_['keep'])}"
                          if receipt["ok"] else f"version_cut NOT verified: {'; '.join(bad) or 'flush failed'}")
    store.log_run(store.connect(), "version_cut", plan_["project"], t0, receipt["ok"], receipt["summary"], receipt)
    return receipt


def version_cut(project, keep=None, apply_=False):
    p = plan(project, keep)
    public = {k: v for k, v in p.items() if not k.startswith("_")}
    if not apply_:
        return {**public, "mode": "plan only (apply=true moves them)"}
    from . import writer
    try:
        return {**public, **apply(p)}
    except (CutRefused, writer.WriterBusy) as e:
        return {**public, "refused": str(e), "ok": False}
