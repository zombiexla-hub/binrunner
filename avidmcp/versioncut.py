"""version_cut (Phase 2, Day AE, class W1/G1): keep only the live cut in CURRENT CUT; superseded versions go to
OLD CUTS (the editor's habit, and the bible's current_cut_max_sequences).

the editor 2026-11-05: "copy, verify, then remove". Avid's API has no delete, but it has MoveBinItems — Avid's own
move: the SAME sequence (same mob id) changes bin, nothing is duplicated or deleted. That is stricter than
copy+delete, so version_cut uses it and verifies from the bin FILES afterwards:
  * every moved sequence is in OLD CUTS with the same mob id and the same media references, and
  * it is gone from CURRENT CUT, and the kept cut is still there, untouched.
Undo (in the receipt): MoveBinItems back from OLD CUTS to CURRENT CUT with the same mob ids.

Safety: write_projects list + Idle (guard.check_write), one writer at a time (writer.job), the bins it
opened are closed again, the plan is shown first (apply=false).
"""
import datetime as dt, os, time

from . import binread, bible as biblemod, project as proj, store
from .guard import WriteRefused
from .mobid import api_id, norm_id


class CutRefused(PermissionError):
    pass


def _bins(name):
    b = (biblemod.load(name) or {}).get("bins") or {}
    cur, old = b.get("current_cut_bin"), b.get("old_cuts_bin")
    if not cur or not old:
        raise CutRefused("the bible needs bins.current_cut_bin and bins.old_cuts_bin")
    return cur, old, int(b.get("current_cut_max_sequences") or 1)


SAME_SAVE_S = 10       # Avid stamps every item of a bin when it saves the bin: dates this close say nothing about age


def too_close(a, b):
    """Two 'last modified' dates that cannot tell which sequence is newer (missing, or written by one bin save)."""
    try:
        return abs((dt.datetime.fromisoformat(a) - dt.datetime.fromisoformat(b)).total_seconds()) < SAME_SAVE_S
    except (TypeError, ValueError):
        return True


def made_later(stay, move):
    """A sequence about to be treated as old although it was MADE after every one treated as live, or None. Avid re-dates
    a sequence that is only moved between bins, so an old cut dragged back in looks like the newest one."""
    if not stay or not move or not all(s.get("created") for s in stay + move):
        return None
    last = max(move, key=lambda s: s["created"])
    return last if last["created"] > max(s["created"] for s in stay) else None


def pick(sequences, wanted):
    """The one sequence called `wanted` (a name or a mob id), or CutRefused."""
    ids = [s for s in sequences if norm_id(s["mob_id"]) == norm_id(wanted) and len(norm_id(wanted)) == 64]
    named = ids or [s for s in sequences if s["name"] == wanted]
    if not named:
        raise CutRefused(f"no sequence named {wanted!r} in CURRENT CUT")
    if len(named) > 1:
        raise CutRefused(f"{len(named)} sequences are called {wanted!r}: give the mob id of the one you mean "
                         f"{[s['mob_id'] for s in named]}")
    return named[0]


def choose(sequences, max_keep=1, keep=None):
    """Which sequences stay (newest by last-modified, or the named one) and which move. Refuses to guess when the
    dates cannot tell the last one that stays from the first one that moves."""
    seqs = sorted(sequences, key=lambda s: s["modified"] or "", reverse=True)
    first = [pick(seqs, keep)] if keep else []
    rest = [s for s in seqs if s not in first]
    n = max(0, max_keep - len(first))
    if n and len(rest) > n and too_close(rest[n - 1]["modified"], rest[n]["modified"]):
        raise CutRefused(f"cannot tell which cut is the live one: {rest[n - 1]['name']!r} and {rest[n]['name']!r} carry the "
                         "same date (Avid re-dates every sequence when it saves a bin). Name the one that stays")
    stay = first + rest[:n]
    later = made_later(stay, [s for s in seqs if s not in stay])
    if later and not keep:
        raise CutRefused(f"cannot tell which cut is the live one: {stay[0]['name']!r} was saved last, but {later['name']!r} was made "
                         "later. Name the one that stays")
    return stay, [s for s in seqs if s not in stay]


def _snap(path):
    s = binread.read_bin(path, with_media=False, with_refs=True)
    if s.error:
        raise CutRefused(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): {"name": i.name, "mob_id": i.mob_id, "modified": i.modified,
                                "created": getattr(i, "created", None), "refs": sorted(i.refs),
                                "kind": i.kind} for i in s.items}


def plan(project, keep=None):
    root = proj.find_project(project)
    name = os.path.basename(root)
    cur, old, max_keep = _bins(name)
    cur_p, old_p = proj.resolve_bin(root, cur), proj.resolve_bin(root, old)
    snap = _snap(cur_p)
    seqs = [v for v in snap.values() if v["kind"] == "sequence"]
    stay, move = choose(seqs, max_keep, keep)
    return {"project": name, "project_path": root, "current_cut": cur_p, "old_cuts": old_p, "max_keep": max_keep,
            "keep": [s["name"] for s in stay], "move": [{"name": s["name"], "mob_id": s["mob_id"], "refs": len(s["refs"])}
                                                        for s in move],
            "_move_full": move, "_stay_full": stay}


def verify(plan_, cur_after, old_after, cur_before=None, old_before=None):
    """Pure check on bin snapshots ({norm id: item}). Returns (ok, problems)."""
    bad = []
    moved = {norm_id(s["mob_id"]) for s in plan_["_move_full"]}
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
    same = lambda x: (x["name"], x["kind"], x["refs"])
    for what, before, after in (("CURRENT CUT", cur_before, cur_after), ("OLD CUTS", old_before, old_after)):
        if before is None:
            continue
        lost = [i["name"] for k, i in before.items() if k not in moved and (k not in after or same(after[k]) != same(i))]
        extra = [i["name"] for k, i in after.items() if k not in before and k not in moved]
        if lost:
            bad.append(f"{len(lost)} other item(s) in {what} changed or are gone: {lost[:3]}")
        if extra:
            bad.append(f"{len(extra)} unexpected item(s) appeared in {what}: {extra[:3]}")
    return not bad, bad


def apply(plan_):
    from .mcapi import MCAPI
    from . import writer
    from .livebins import LiveBinError, Session
    t0 = time.time()
    receipt = {"project": plan_["project"], "kept": plan_["keep"], "moved": [], "notes": [],
               "started": dt.datetime.now().isoformat(timespec="seconds")}
    if not plan_["move"]:
        receipt.update(ok=True, summary="CURRENT CUT already holds only the live cut; nothing to move")
        return receipt
    cur, old = plan_["current_cut"], plan_["old_cuts"]
    ids = [api_id(s["mob_id"]) for s in plan_["_move_full"]]
    error, bad = None, []
    with writer.job("version_cut", plan_["project"]) as j:
        c = MCAPI(timeout=30.0)
        s = Session(c, plan_["project_path"], "version_cut", [cur, old])
        try:
            with s:
                receipt["backup"] = s.backup
                cur0, old0 = _snap(cur), _snap(old)
                gone = [x["name"] for x in plan_["_move_full"] + plan_["_stay_full"] if norm_id(x["mob_id"]) not in cur0]
                clash = [x["name"] for x in plan_["_move_full"] if norm_id(x["mob_id"]) in old0]
                if gone:
                    raise CutRefused(f"CURRENT CUT changed since the plan ({', '.join(gone[:3])} is not there): run it again")
                if clash:                    # Avid would make '<name>.AutoCopy.NN' instead of moving it
                    raise CutRefused(f"already in OLD CUTS: {', '.join(clash[:3])}; nothing was moved")
                for p in (cur, old):
                    s.open(p)
                j.step("move")
                try:
                    s.change("MoveBinItems", {"source_bin_path": cur, "destination_bin_path": old, "mob_id": ids},
                             [x["name"] for x in plan_["_move_full"]])
                except Exception as e:
                    error = f"MoveBinItems failed: {type(e).__name__}: {str(e)[:200]}"
                j.step("flush")              # close = Avid writes the bin; then read the FILES, not the API
                receipt["flushed"] = all([s.save(p, wait=not error) for p in (cur, old)])
                j.step("verify")
                cur1, old1 = _snap(cur), _snap(old)
                _, bad = verify(plan_, cur1, old1, cur0, old0)
                there = [x for x in plan_["_move_full"] if norm_id(x["mob_id"]) in old1 and norm_id(x["mob_id"]) not in cur1]
                receipt["moved"] = [x["name"] for x in there]
                if there:
                    receipt["undo"] = {"tool": "MoveBinItems", "source_bin_path": old, "destination_bin_path": cur,
                                       "mob_id": [api_id(x["mob_id"]) for x in there]}
                s.record("verified", bad or "ok")
        except (WriteRefused, LiveBinError) as e:
            if "backup" not in receipt:      # nothing was touched yet
                raise CutRefused(str(e))
            error = str(e)
        except CutRefused:
            raise
        except Exception as e:
            error = f"{type(e).__name__}: {str(e)[:200]}"
        receipt["notes"] += s.notes
    ok = not bad and not error and bool(receipt.get("flushed"))
    receipt.update(ok=ok, problems=bad, seconds=round(time.time() - t0, 1))
    if error:
        receipt["error"] = error
    receipt["summary"] = (f"moved {len(ids)} superseded cut(s) to OLD CUTS, kept {', '.join(plan_['keep'])}" if ok
                          else f"version_cut NOT verified: {'; '.join(([error] if error else []) + bad) or 'the bins did not save'}"
                               f" (backup {receipt.get('backup')})")
    store.log_run(store.connect(), "version_cut", plan_["project"], t0, ok, receipt["summary"], receipt)
    return receipt


def version_cut(project, keep=None, apply_=False):
    try:
        p = plan(project, keep)
    except CutRefused as e:
        return {"project": project, "ok": False, "refused": str(e)}
    public = {k: v for k, v in p.items() if not k.startswith("_")}
    if not apply_:
        return {**public, "mode": "plan only (apply=true moves them)"}
    from . import confirm, writer
    from .livebins import planned
    changed = confirm.changed_since_yes("version_cut", project, public)
    if changed:
        return {**public, "ok": False, "refused": changed}
    try:
        with planned(p, lambda: plan(project, keep)):
            return {**public, **apply(p)}
    except (CutRefused, writer.WriterBusy) as e:
        return {**public, "refused": str(e), "ok": False}
