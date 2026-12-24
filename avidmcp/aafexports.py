"""Keep the cut bin clean after an AAF export (the editor 2026-11-09).

Avid's AAF export drops '<cut>.Exported.NN' into the sequence's own bin. the editor: AAF turnovers may run on real
projects only if those copies go to their own bin, 'AAF EXPORTS'. This moves them there with Avid's own
MoveBinItems (same mob id, nothing duplicated or deleted), after backing both bin files up, and verifies from the
bin FILES that (1) they left the cut bin, (2) they arrived with the same mob ids, (3) every other item in the
cut bin is untouched. Narrow by design: only sequences named *.Exported.NN, only into AAF EXPORTS.
"""
import os, re, time

from . import binread, project as proj, store
from .mobid import api_id, norm_id

DEST = "AAF EXPORTS"
EXPORTED = re.compile(r"\.Exported\.\d+(_EXPORT)?$")   # Binrunner tags them _EXPORT (the editor 11-13)


def _all(path):
    """{mob id: (name, kind, color)} of a bin file. An unreadable bin raises: it must never look like an empty one."""
    s = binread.read_bin(path, with_media=False)
    if s.error:
        raise RuntimeError(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): (i.name, i.kind, i.color) for i in s.items}


def _seqs(path):
    return {m: v[0] for m, v in _all(path).items() if v[1] == "sequence"}


def tidy(c, project_root, bin_path, only=None, ids=None):
    """Move *.Exported.NN sequences (optionally only those names / mob ids) from bin_path to <project>/AAF EXPORTS.avb.
    c = an MCAPI client; the caller holds the writer lock. Never raises for something Avid did -> receipt dict."""
    from .guard import WriteRefused, check_export
    from .livebins import LiveBinError, Session, create_bin
    rc = {"bin": os.path.basename(bin_path), "dest": DEST, "moved": [], "notes": []}
    dest = os.path.join(project_root, DEST + ".avb")
    pick = lambda items: {m: v for m, v in items.items() if v[1] == "sequence" and EXPORTED.search(v[0])
                          and (only is None or v[0] in only) and (ids is None or m in ids)}
    bad, asked, move = [], False, {}
    try:
        if not pick(_all(bin_path)):
            rc.update(ok=True, summary="no .Exported copies in the bin")
            return rc
        if not os.path.exists(dest):
            check_export(c, project_root)
            create_bin(c, project_root, DEST)
        with Session(c, project_root, "aaf_exports", [bin_path, dest], export=True, steady=True) as s:
            rc["backup"] = s.backup
            before, dest_before = _all(bin_path), _all(dest)
            move = pick(before)
            clash = [v[0] for m, v in move.items() if m in dest_before]
            if clash:                                   # Avid would make '.AutoCopy' duplicates
                raise LiveBinError(f"{', '.join(clash[:3])} already in {DEST}; nothing was moved")
            for p in (bin_path, dest):                  # writable, freshly opened (an export may have left it read-only)
                s.open(p)
            asked = True
            try:
                r = s.change("MoveBinItems", {"source_bin_path": bin_path, "destination_bin_path": dest,
                                              "mob_id": [api_id(m) for m in move]}, [v[0] for v in move.values()])
                rc["api"] = (r.get("header") or {}).get("status")
            except Exception as e:
                bad.append(f"stopped: {type(e).__name__}: {str(e)[:200]}")
            rc["flushed"] = all([s.save(p, wait=not bad) for p in (bin_path, dest)])
            after, dest_after = _all(bin_path), _all(dest)
            there = {m: v for m, v in move.items() if m in dest_after and m not in after}
            rc["moved"] = sorted(v[0] for v in there.values())
            if there:
                rc["undo"] = {"tool": "MoveBinItems", "source_bin_path": dest, "destination_bin_path": bin_path,
                              "mob_id": [api_id(m) for m in there]}
            for m, v in move.items():
                if m in after:
                    bad.append(f"{v[0]} is still in {rc['bin']}")
                if dest_after.get(m, (None,))[0] != v[0]:
                    bad.append(f"{v[0]} did not arrive in {DEST} with the same mob id")
            for what, was, now in ((rc["bin"], before, after), (DEST, dest_before, dest_after)):
                kept = {m: v[:2] for m, v in was.items() if m not in move}
                if {m: (now.get(m) or (None, None))[:2] for m in kept} != kept:
                    bad.append(f"other items in {what} changed or are gone")
                extra = [v[0] for m, v in now.items() if m not in was and m not in move]
                if extra:
                    bad.append(f"{len(extra)} unexpected item(s) appeared in {what}: {extra[:3]}")
            s.record("verified", bad or "ok")
        rc["notes"] += s.notes
    except (LiveBinError, WriteRefused) as e:
        if not asked:
            return {**rc, "ok": False, "summary": f"not moved: {e}"}
        bad.append(str(e))
    except Exception as e:
        bad.append(f"{type(e).__name__}: {str(e)[:200]}")
    if not bad and rc.get("flushed"):
        # house sequence_labels (the editor 11-13): export copies are purple + '_EXPORT' (Avid copies the cut's green)
        from .projtidy import COLORS, apply_labels
        lab = apply_labels(c, [{"bin": DEST, "path": dest, "mob_id": m, "name": v[0],
                                "new_name": v[0] if v[0].endswith("_EXPORT") else v[0] + "_EXPORT", "color": COLORS["export"],
                                "role": "export", "was": v[2]} for m, v in move.items()], project_root, export=True)
        rc["labelled"] = sum(x["ok"] for x in lab)
        rc["label_undo"] = [{"name": x["new_name"], **{"to_" + k: v for k, v in x["undo"].items()}} for x in lab]
        if rc["labelled"] != len(move):
            why = next((x["problem"] for x in lab if x.get("problem")), "the bin file does not show them")
            bad.append(f"moved, but the purple '_EXPORT' label did not stick: {why}")
    ok = not bad and bool(rc.get("flushed"))
    rc.update(ok=ok, problems=bad,
              summary=(f"moved {len(move)} .Exported cop{'y' if len(move) == 1 else 'ies'} to {DEST}" if ok
                       else f"NOT verified: {'; '.join(bad) or 'the bins did not save'} (backup: {rc.get('backup')})"))
    return rc


def tidy_exports(project, apply_=False):
    """Standalone: move every .Exported copy out of the cut bins (CURRENT CUT / OLD CUTS) into AAF EXPORTS."""
    from .mcapi import MCAPI
    from .guard import check_export, WriteRefused
    from .output import _cuts_bins
    from . import confirm, writer
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    bins = _cuts_bins(root, name)
    found = {os.path.relpath(b, root): sorted(n for n in _seqs(b).values() if EXPORTED.search(n)) for b in bins}
    p = {"project": name, "would_move": found, "dest": DEST}
    if not apply_:
        return {**p, "mode": "plan only"}
    changed = confirm.changed_since_yes("tidy_exports", project, p)
    if changed:
        return {**p, "ok": False, "refused": changed}
    out = []
    try:
        with writer.job("tidy_exports", name):
            c = MCAPI(timeout=30.0)
            check_export(c, root)
            for b in bins:
                if found[os.path.relpath(b, root)]:
                    out.append(tidy(c, root, b))
                    if not out[-1]["ok"]:
                        break
    except (WriteRefused, writer.WriterBusy) as e:
        return {"project": name, "ok": False, "refused": str(e), "receipts": out}
    ok = all(r["ok"] for r in out)
    store.log_run(store.connect(), "tidy_exports", name, t0, ok, "; ".join(r["summary"] for r in out) or "nothing to move", {})
    return {"project": name, "ok": ok, "receipts": out, "seconds": round(time.time() - t0, 1)}
