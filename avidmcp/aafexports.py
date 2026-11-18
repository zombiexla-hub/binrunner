"""Keep the cut bin clean after an AAF export (the editor 2026-11-09).

Avid's AAF export drops '<cut>.Exported.NN' into the sequence's own bin. the editor: AAF turnovers may run on real
projects only if those copies go to their own bin, 'AAF EXPORTS'. This moves them there with Avid's own
MoveBinItems (same mob id, nothing duplicated or deleted), after backing both bin files up, and verifies from the
bin FILES that (1) they left the cut bin, (2) they arrived with the same mob ids, (3) every other item in the
cut bin is untouched. Narrow by design: only sequences named *.Exported.NN, only into AAF EXPORTS.
"""
import datetime as dt, os, re, shutil, time

from . import binread, project as proj, store
from .mobid import api_id, norm_id

DEST = "AAF EXPORTS"
EXPORTED = re.compile(r"\.Exported\.\d+(_EXPORT)?$")   # Binrunner tags them _EXPORT (the editor 11-13)


def _seqs(path):
    s = binread.read_bin(path, with_media=False)
    return {norm_id(i.mob_id): i.name for i in s.items}


def tidy(c, project_root, bin_path, only=None):
    """Move *.Exported.NN sequences (optionally only those names) from bin_path to <project>/AAF EXPORTS.avb.
    c = an MCAPI client; the caller holds the writer lock and has checked Avid is Idle. -> receipt dict."""
    rc = {"bin": os.path.basename(bin_path), "dest": DEST, "moved": [], "notes": []}
    before = _seqs(bin_path)
    move = {m: n for m, n in before.items() if EXPORTED.search(n) and (only is None or n in only)}
    if not move:
        rc.update(ok=True, summary="no .Exported copies in the bin")
        return rc
    dest = os.path.join(project_root, DEST + ".avb")
    if not os.path.exists(dest):
        c.call("CreateBin", {"folder_path": "", "bin_name": DEST, "option": "FloatBin"}); time.sleep(2.0)
        for _ in range(10):
            if os.path.exists(dest):
                break
            time.sleep(1.0)
        if not os.path.exists(dest):
            rc.update(ok=False, summary=f"could not create {DEST}; the copies stay in {rc['bin']}")
            return rc
    bk = os.path.expanduser(f"~/.binrunner/backups/aaf_exports/{dt.datetime.now():%y%m%d-%H%M%S}")
    os.makedirs(bk, exist_ok=True)
    for p in (bin_path, dest):
        shutil.copy2(p, os.path.join(bk, os.path.basename(p)))
    rc["backup"] = bk
    dest_before = _seqs(dest)
    for p in (bin_path, dest):            # writable, freshly opened (an export may have left the cut bin read-only)
        try:
            c.call("CloseBin", {"bin_path": p}); time.sleep(1.0)
        except Exception:
            pass
        c.call("OpenBin", {"bin_path": p, "read_only": False}); time.sleep(2.0)
    mt = {p: os.path.getmtime(p) for p in (bin_path, dest)}
    ids = [api_id(m) for m in move]
    r = c.call("MoveBinItems", {"source_bin_path": bin_path, "destination_bin_path": dest, "mob_id": ids})
    rc["api"] = (r.get("header") or {}).get("status")
    time.sleep(1.5)
    for p in (bin_path, dest):            # close = Avid writes the bin to disk; then read the FILES
        try:
            c.call("CloseBin", {"bin_path": p}); time.sleep(2.0)
        except Exception as e:
            rc["notes"].append(f"close {os.path.basename(p)}: {type(e).__name__}")
    rc["flushed"] = all(os.path.getmtime(p) != mt[p] for p in (bin_path, dest))
    after, dest_after = _seqs(bin_path), _seqs(dest)
    bad = []
    for m, n in move.items():
        if m in after:
            bad.append(f"{n} is still in {rc['bin']}")
        if dest_after.get(m) != n:
            bad.append(f"{n} did not arrive in {DEST} with the same mob id")
    kept = {m: n for m, n in before.items() if m not in move}
    if {m: after.get(m) for m in kept} != kept:
        bad.append(f"other items in {rc['bin']} changed")
    lost = {m for m in dest_before if m not in dest_after}
    if lost:
        bad.append(f"{len(lost)} item(s) that were in {DEST} are gone")
    if not bad and rc["flushed"]:
        # house sequence_labels (the editor 11-13): export copies are purple + '_EXPORT' (Avid copies the cut's green)
        try:
            from .projtidy import COLORS, apply_labels
            steps = [{"bin": DEST, "path": dest, "mob_id": m, "name": n,
                      "new_name": n if n.endswith("_EXPORT") else n + "_EXPORT", "color": COLORS["export"],
                      "role": "export", "was": ""} for m, n in move.items()]
            lab = apply_labels(c, steps)
            rc["labelled"] = sum(x["ok"] for x in lab)
            if not all(x["ok"] for x in lab):
                rc["notes"].append("labelling the export copies did not verify")
        except Exception as e:
            rc["notes"].append(f"label export copies: {type(e).__name__}: {e}")
    rc.update(ok=not bad and rc["flushed"], problems=bad, moved=sorted(move.values()),
              undo={"tool": "MoveBinItems", "source_bin_path": dest, "destination_bin_path": bin_path, "mob_id": ids},
              summary=(f"moved {len(move)} .Exported cop{'y' if len(move) == 1 else 'ies'} to {DEST}" if not bad and rc["flushed"]
                       else f"NOT verified: {'; '.join(bad) or 'bins did not flush to disk'} (backup: {bk})"))
    return rc


def tidy_exports(project, apply_=False):
    """Standalone: move every .Exported copy out of the cut bins (CURRENT CUT / OLD CUTS) into AAF EXPORTS."""
    from .mcapi import MCAPI
    from .guard import check_export, WriteRefused
    from .output import _cuts_bins
    from . import writer
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    bins = _cuts_bins(root, name)
    found = {os.path.basename(b): sorted(n for n in _seqs(b).values() if EXPORTED.search(n)) for b in bins}
    if not apply_:
        return {"project": name, "mode": "plan only", "would_move": found, "dest": DEST}
    c = MCAPI(timeout=10.0)
    try:
        pp = check_export(c)
    except WriteRefused as e:
        return {"project": name, "ok": False, "refused": str(e)}
    if os.path.basename(os.path.normpath(pp)) != name:
        return {"project": name, "ok": False, "refused": f"open project is not {name!r}"}
    out = []
    with writer.job("tidy_exports", name):
        for b in bins:
            if found.get(os.path.basename(b)):
                out.append(tidy(c, root, b))
    ok = all(r["ok"] for r in out)
    store.log_run(store.connect(), "tidy_exports", name, t0, ok, "; ".join(r["summary"] for r in out) or "nothing to move", {})
    return {"project": name, "ok": ok, "receipts": out, "seconds": round(time.time() - t0, 1)}
