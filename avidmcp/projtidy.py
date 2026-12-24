"""project_tidy: put a project's bins in order (the editor 2026-11-12).

Rules (the editor): the CURRENT CUT bin holds only the current cut; old cuts live in OLD CUTS; the cut's decomposed /
support clips go to their own bin next to it ('<cut bin> - SOURCES'). Loose root bins are filed into the
archive folder; empty bins and Binrunner's own test bins go to a '_BINRUNNER' folder. Binrunner never deletes.

Two kinds of step:
  items  - Avid's MoveBinItems (Avid open, writer lock, write guard). Same mob ids, nothing duplicated.
           Every move: both bins closed so Avid saves them, backed up, then verified from the bin FILES; for the cut bin also
           that the live cut still resolves every source (Avid keeps hidden copies of what a sequence uses).
  files  - moving whole .avb files between project folders. Only with Avid NOT running (Avid caches the bin tree).
plan (apply=False) is read-only and is what the editor reviews.
"""
import os, time

from . import binread, project as proj, store
from .mobid import api_id, norm_id

SOURCES_SUFFIX = " - SOURCES"
BR_FOLDER = "_BINRUNNER"


def _items(path):
    s = binread.read_bin(path, with_media=False)
    if s.error:                                 # an unreadable bin must never look like an empty one
        raise RuntimeError(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): (i.name, i.kind, i.modified or "", getattr(i, "created", None)) for i in s.items}


def _bins(root):
    return proj.list_bins(root, include_trash=True)


def _find(bins, needle, folder_hint=None):
    hits = [b for b in bins if not b["trash"] and needle.lower() in os.path.basename(b["bin"]).lower()
            and not os.path.basename(b["bin"]).endswith(SOURCES_SUFFIX)       # 'CURRENT CUT - SOURCES' is not the cut bin
            and (folder_hint is None or folder_hint.lower() in b["folder"].lower())]
    return hits[0] if len(hits) == 1 else None


def _live(items, wanted=None):
    """Mob id of the live cut in a CURRENT CUT bin's items: the one named, else the newest. ValueError when the dates
    cannot tell (Avid re-dates every sequence when it saves a bin)."""
    from .versioncut import CutRefused, choose
    seqs = [{"mob_id": m, "name": v[0], "modified": v[2], "created": v[3] if len(v) > 3 else None} for m, v in items.items() if v[1] == "sequence"]
    if not seqs:
        return None
    try:
        return choose(seqs, 1, wanted)[0][0]["mob_id"]
    except CutRefused as e:
        raise ValueError(str(e))


def plan(project, old_cuts_from=(), file_into_archive=(), keep_root=(), archive_folder_hint="ARCHIVAL", live_cut=None):
    """Read-only. -> {'items': [steps], 'files': [steps], 'notes': [...]}"""
    root = proj.find_project(project)
    bins = _bins(root)
    steps, files, notes = [], [], []
    cur = _find(bins, "CURRENT CUT", "CUTS")
    old = _find(bins, "OLD CUT", "CUTS")
    if not cur or not old:
        return {"project": os.path.basename(root), "error": "could not find exactly one CURRENT CUT and one OLD CUTS bin"}
    it = _items(cur["path"])
    try:
        live = _live(it, live_cut)
    except ValueError as e:
        return {"project": os.path.basename(root), "error": f"{e} (live_cut=...)"}
    others_seq = [m for m, v in it.items() if v[1] == "sequence" and m != live]
    if others_seq:
        steps.append({"what": "older sequences out of CURRENT CUT", "from": cur["bin"], "to": old["bin"],
                      "mob_ids": others_seq, "names": [it[m][0] for m in others_seq]})
    support = [m for m, v in it.items() if v[1] != "sequence"]
    if support:
        dest = os.path.join(cur["folder"], os.path.basename(cur["bin"]) + SOURCES_SUFFIX)
        steps.append({"what": "decomposed/support clips out of CURRENT CUT", "from": cur["bin"], "to": dest,
                      "mob_ids": support, "names": sorted({it[m][0] for m in support})[:8], "count": len(support),
                      "create": True})
    for needle in old_cuts_from:
        b = _find(bins, needle)
        if not b:
            notes.append(f"bin {needle!r}: not found or ambiguous, skipped")
            continue
        bi = _items(b["path"])
        s = [m for m, v in bi.items() if v[1] == "sequence"]
        if s:
            steps.append({"what": f"sequences from {os.path.basename(b['bin'])} to OLD CUTS", "from": b["bin"], "to": old["bin"],
                          "mob_ids": s, "names": [bi[m][0] for m in s]})
    arch = sorted({b["folder"] for b in bins if archive_folder_hint.lower() in b["folder"].lower() and not b["trash"]},
                  key=len)
    arch = arch[0] if arch else None
    for needle in file_into_archive:
        b = next((x for x in bins if x["folder"] == "" and os.path.basename(x["bin"]) == needle), None)
        if b and arch and needle not in keep_root:
            files.append({"what": "file loose root bin into the archive folder", "bin": b["bin"], "to_folder": arch})
    for b in bins:
        name = os.path.basename(b["bin"])
        if b["trash"] or b["folder"].startswith(BR_FOLDER):
            continue
        try:
            empty = not _items(b["path"])
        except RuntimeError as e:
            notes.append(f"{b['bin']}: {e}; left where it is")
            continue
        br_test = name.startswith(("BR_SPIKE", "BR TEST", "BR GROUPS 2611", "BR ONLINE SPIKE", "BR MULTICAM", "BR GROUPS MC", "BR PULLS"))
        if (empty or br_test) and name not in keep_root and b["path"] != cur["path"]:
            files.append({"what": "empty bin" if empty else "Binrunner test bin", "bin": b["bin"], "to_folder": BR_FOLDER})
    return {"project": os.path.basename(root), "live_cut": it[live][0] if live else None, "live_id": live,
            "cut_bin": cur["bin"], "items": steps,
            "files": files, "notes": notes}


def _move(c, root, src_rel, dest_rel, mob_ids, create=False, check_cut=None):
    """One move between two bins, in a Session. Never raises for something Avid did: the receipt says what is where."""
    from .livebins import LiveBinError, Session, create_bin
    from .guard import WriteRefused, check_write
    src = os.path.join(root, src_rel + ".avb")
    dest = os.path.join(root, dest_rel + ".avb")
    rc = {"from": src_rel, "to": dest_rel, "count": len(mob_ids), "notes": []}
    want, bad, asked = set(mob_ids), [], False
    try:
        if not os.path.exists(dest):
            if not create:
                return {**rc, "ok": False, "summary": f"{dest_rel} does not exist"}
            check_write(c, root)
            create_bin(c, root, dest_rel)
            rc["created"] = True
        with Session(c, root, "project_tidy", [src, dest]) as s:
            rc["backup"] = s.backup
            before, dest_before = _items(src), _items(dest)
            gone = [m for m in mob_ids if m not in before]
            clash = [m for m in mob_ids if m in dest_before]
            if gone:
                return {**rc, "ok": False, "summary": f"{len(gone)} item(s) are no longer in {src_rel}: run the plan again; not moved"}
            if clash:
                # Avid answers a move into a bin that already holds the mob with a NEW mob '<name>.AutoCopy.NN' (seen 11-13)
                return {**rc, "ok": False, "clash": len(clash),
                        "summary": f"{len(clash)} item(s) already in {dest_rel}: Avid would make .AutoCopy duplicates; not moved"}
            for p in (src, dest):
                s.open(p)
            try:
                for i in range(0, len(mob_ids), 100):           # batches: one huge request is a long Avid stall
                    asked = True
                    r = s.change("MoveBinItems", {"source_bin_path": src, "destination_bin_path": dest,
                                                  "mob_id": [api_id(m) for m in mob_ids[i:i + 100]]}, mob_ids[i:i + 100])
                    rc.setdefault("api", []).append((r.get("header") or {}).get("status"))
            except Exception as e:                              # part of it may have moved: read the bins and say so
                bad.append(f"stopped: {type(e).__name__}: {str(e)[:200]}")
            rc["flushed"] = all([s.save(p, wait=not bad) for p in (src, dest)])
            after, dest_after = _items(src), _items(dest)
            there = [m for m in mob_ids if m in dest_after and m not in after]
            rc["moved"] = len(there)
            if there:
                rc["undo"] = {"tool": "MoveBinItems", "source_bin_path": dest, "destination_bin_path": src,
                              "mob_id": [api_id(m) for m in there]}
            bad += [f"{before[m][0]} still in {src_rel}" for m in want if m in after][:5]
            bad += [f"{before[m][0]} missing from {dest_rel}" for m in want if m not in dest_after][:5]
            # Avid re-stamps 'modified' on every item when it saves a bin: compare name + kind only
            for rel, was, now in ((src_rel, before, after), (dest_rel, dest_before, dest_after)):
                kept = {m: v[:2] for m, v in was.items() if m not in want}
                if {m: (now.get(m) or (None, None))[:2] for m in kept} != kept:
                    bad.append(f"other items in {rel} changed or are gone")
                extra = [v[0] for m, v in now.items() if m not in was and m not in want]
                if extra:
                    bad.append(f"Avid added {len(extra)} unexpected item(s) to {rel}: {extra[:3]}")
            if check_cut:
                from .cutwalk import walk
                w = walk(src, check_cut)
                miss = sum(1 for x in w["sources"].values() if x.get("missing_mob"))
                rc["cut_sources_missing"] = miss
                if miss:
                    bad.append(f"the live cut lost {miss} source(s)")
            s.record("verified", bad or "ok")
        rc["notes"] += s.notes
    except (LiveBinError, WriteRefused) as e:
        if not asked:
            return {**rc, "ok": False, "summary": f"not moved: {e}"}
        bad.append(str(e))
    except Exception as e:
        bad.append(f"{type(e).__name__}: {str(e)[:200]}")
    ok = not bad and bool(rc.get("flushed"))
    rc.update(ok=ok, problems=bad,
              summary=(f"moved {len(want)} item(s) {src_rel} -> {dest_rel}" if ok
                       else f"NOT verified: {'; '.join(bad) or 'the bins did not save'} (backup {rc.get('backup')})"))
    return rc


def _avid_running():
    import subprocess
    return subprocess.run(["pgrep", "-x", "AvidMediaComposer"], capture_output=True).returncode == 0


def _move_files(root, files):
    """Whole-bin moves with Avid closed. Stops at the first failure; every move already made is in the receipt."""
    from .livebins import back_up, backup_dir
    done, bk = [], None
    for f in files:
        src = os.path.join(root, f["bin"] + ".avb")
        dst = os.path.join(root, f["to_folder"], os.path.basename(src))
        try:
            if _avid_running():
                raise RuntimeError("Avid was started; stopped here")
            if os.path.lexists(dst):
                done.append({**f, "ok": False, "summary": "a bin with that name is already there"})
                continue
            bk = bk or backup_dir("project_tidy")
            back_up(bk, root, [src])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(src, dst)
            done.append({**f, "ok": os.path.exists(dst) and not os.path.exists(src), "backup": bk,
                         "undo": {"move": dst, "back_to": src}})
        except (OSError, RuntimeError) as e:
            done.append({**f, "ok": False, "summary": f"{type(e).__name__}: {e}"})
            break
    return done


def project_tidy(project, apply_=False, stage="items", **rules):
    """stage='items': MoveBinItems steps (Avid open). stage='files': whole-bin moves (Avid closed). plan when not apply_."""
    from . import confirm, writer
    t0 = time.time()
    p = plan(project, **rules)
    if "error" in p or not apply_:
        return {**p, "mode": "plan only" if not apply_ else "refused", **({"ok": False} if "error" in p else {})}
    root = proj.find_project(project)
    name = os.path.basename(root)
    if stage not in ("items", "files"):
        return {"project": name, "ok": False, "refused": f"unknown stage {stage!r}: use 'items' or 'files'"}
    from .guard import WriteRefused, check_write, may_write, why_not
    if not may_write(root):            # 'files' runs with Avid closed, so check_write cannot cover it
        return {"project": name, "ok": False, "refused": why_not(root)}
    changed = confirm.changed_since_yes("project_tidy", project, p)
    if changed:
        return {**p, "ok": False, "refused": changed}
    done = []
    try:
        with writer.job("project_tidy", name) as j:
            if stage == "items":
                from .mcapi import MCAPI
                c = MCAPI(timeout=30.0)
                check_write(c, root)
                for n, s in enumerate(p["items"], 1):
                    j.step(f"move {n}/{len(p['items'])}")
                    done.append(_move(c, root, s["from"], s["to"], s["mob_ids"], create=s.get("create", False),
                                      check_cut=p["live_id"] if s["from"] == p["cut_bin"] else None))
                    if not done[-1]["ok"]:
                        break                                       # stop at the first unverified move
            else:
                if _avid_running():
                    return {"project": name, "ok": False, "refused": "Avid is running: whole-bin moves need Avid closed"}
                done = _move_files(root, p["files"])
    except (WriteRefused, writer.WriterBusy) as e:
        return {"project": name, "ok": False, "refused": str(e), "steps": done}
    todo = len(p["items"] if stage == "items" else p["files"])
    ok = all(d["ok"] for d in done) and len(done) == todo
    store.log_run(store.connect(), "project_tidy", name, t0, ok, f"{stage}: {sum(d['ok'] for d in done)}/{todo} steps", {})
    return {"project": name, "stage": stage, "ok": ok, "steps": done, "not_started": todo - len(done),
            "seconds": round(time.time() - t0, 1)}


# ---- category sort of a cut's support clips (the editor 11-13: "sorted into a proper category") --------------------------
CATS = ("INTERVIEWS", "SOCIAL", "MUSIC", "SFX", "GRAPHICS & STILLS", "B-ROLL & OTHER")
SOURCES_FOLDER = "CUT SOURCES"
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".heic", ".psd", ".tif", ".tiff", ".gif", ".bmp", ".webp")


def category(item, music_dirs=None, sfx_dirs=None):
    """One of CATS for a bin Item read with media. Name + original-file folders decide; first match wins."""
    import re
    from .cuesheet import classify, MUSIC_DIRS, SFX_DIRS
    # decomposed/managed clips point at MXF in Avid MediaFiles: the ORIGINAL source file says what the clip is
    rank = {"source_file": 0, "linked": 1, "managed": 2}
    g = lambda m, k: (m.get(k) if isinstance(m, dict) else getattr(m, k, "")) or ""
    paths = [g(m, "path") for m in sorted(item.media or [], key=lambda m: rank.get(g(m, "kind"), 3)) if g(m, "path")]
    p = paths[0] if paths else ""
    low = (item.name + " " + " ".join(paths)).lower()
    k = classify(p, item.name, music_dirs or MUSIC_DIRS, sfx_dirs or SFX_DIRS) if p else None
    if k == "sfx":
        return "SFX"
    if k == "music" and os.path.splitext(p)[1].lower() not in (".mov", ".mp4", ".mxf"):
        return "MUSIC"
    if item.kind == "effect" or "matte key" in low or "_qtrle" in low or "title" in low \
            or os.path.splitext(p)[1].lower() in IMAGE_EXT or re.search(r"\.(png|jpe?g|heic)\b", low) \
            or any(t in low for t in ("screenshot", "/photos/", "/stills/", "/gfx", "graphic")):
        return "GRAPHICS & STILLS"
    if "interview" in low:
        return "INTERVIEWS"
    if any(t in low for t in ("socialmedia", "social media", "/social", "snapinsta", "_prores_422_", "_prores_proxy")):
        return "SOCIAL"
    if k == "music":
        return "MUSIC"
    return "B-ROLL & OTHER"


def sort_plan(project, from_bins):
    """Read-only: every non-sequence item in from_bins -> its category bin under <CUTS folder>/CUT SOURCES."""
    root = proj.find_project(project)
    bins = _bins(root)
    cur = _find(bins, "CURRENT CUT", "CUTS")
    folder = os.path.join(cur["folder"], SOURCES_FOLDER) if cur else SOURCES_FOLDER
    moves, counts = {}, {}
    for rel in from_bins:
        s = binread.read_bin(os.path.join(root, rel + ".avb"), with_media=True)
        for it in s.items:
            if it.kind == "sequence":
                continue
            cat = category(it)
            dest = os.path.join(folder, f"{SOURCES_FOLDER} - {cat}")
            moves.setdefault((rel, dest), []).append(norm_id(it.mob_id))
            counts.setdefault(cat, []).append(it.name)
    return {"project": os.path.basename(root), "folder": folder,
            "moves": [{"from": a, "to": b, "mob_ids": ids} for (a, b), ids in moves.items()],
            "counts": {k: len(v) for k, v in counts.items()}, "examples": {k: v[:4] for k, v in counts.items()}}


# ---- sequence labels (the editor 11-13) -----------------------------------------------------------------------------------
# current cut = green, renamed Show_YYMMDD_INITIALS (date of its last real change; LG, or BR if Binrunner built it);
# FINAL (delivered) = blue + '_FINAL'; export copies (.Exported / AAF EXPORTS) = purple + '_EXPORT'; all else red.
COLORS = {"current": "#65c453", "final": "#3c6fd6", "export": "#8e4fc9", "other": "#c73939"}
SKIP_FOLDERS = ("Trash", BR_FOLDER)


def label_plan(project, show, last_change, finals=(), initials=""):
    """Read-only. last_change: 'YYMMDD' of the current cut's last real change. -> [{bin, mob_id, name, new_name, color}]"""
    import re
    from . import config
    initials = initials or config.setting("initials", "") or ""
    root = proj.find_project(project)
    bins = _bins(root)
    cur = _find(bins, "CURRENT CUT", "CUTS")
    if not cur:
        raise ValueError("could not find exactly one CURRENT CUT bin")
    cuts = [v[0] for v in _items(cur["path"]).values() if v[1] == "sequence"]
    if len(cuts) > 1:                           # they would all get the same name
        raise ValueError(f"{cur['bin']} holds {len(cuts)} sequences {cuts[:4]}: run version_cut first")
    out = []
    for b in bins:
        if b["trash"] or b["bin"].split(os.sep)[0] in SKIP_FOLDERS:
            continue
        got = binread.read_bin(b["path"], with_media=False)
        if got.error:
            raise RuntimeError(f"cannot read {b['bin']}: {got.error}")
        for it in got.items:
            if it.kind != "sequence":
                continue
            n = it.name
            if b["path"] == cur["path"]:
                role, new = "current", f"{show}_{last_change}" + (f"_{initials}" if initials else "")
            elif re.search(r"\.Exported\.\d+", n) or os.path.basename(b["bin"]) == "AAF EXPORTS":
                role, new = "export", n if n.endswith("_EXPORT") else n + "_EXPORT"
            elif n in finals or n.removesuffix("_FINAL") in finals:
                role, new = "final", n if n.endswith("_FINAL") else n + "_FINAL"
            else:
                role, new = "other", n
            want = COLORS[role]
            if new != n or (it.color or "").lower() != want:
                out.append({"bin": b["bin"], "path": b["path"], "mob_id": norm_id(it.mob_id), "name": n,
                            "new_name": new, "color": want, "role": role, "was": it.color})
    return out


def apply_labels(c, steps, root, export=False):
    """c = MCAPI client; the caller holds the writer lock. Bin by bin, each in a Session, verified from the bin files.
    export=True: Binrunner's own export copies in a real project (aafexports), under the export guard."""
    from .livebins import LiveBinError, Session, checked, settle
    from .guard import WriteRefused
    res, by_bin = [], {}
    for s in steps:
        by_bin.setdefault(s["path"], []).append(s)
    look = lambda path: {m: (n, (col or "").lower()) for m, (n, col) in _colors(path).items()}
    for path, ss in by_bin.items():
        why, got, bk, before = None, {}, None, {}
        try:
            with Session(c, root, "labels", [path], export=export, steady=True) as job:
                bk, before = job.backup, look(path)
                moved = [s["name"] for s in ss if before.get(s["mob_id"], (None,))[0] != s["name"]]
                if moved:
                    raise LiveBinError(f"changed since the plan: {', '.join(moved[:3])}; this bin was left alone")
                job.open(path)
                try:
                    job.check()
                    for s in ss:
                        cols = [("Color", s["color"])] + ([("Name", s["new_name"])] if s["new_name"] != s["name"] else [])
                        job.record("SetMobInfo", {"mob": s["mob_id"], "was": before[s["mob_id"]], "to": cols}, "asked")
                        for col, val in cols:
                            r = checked("SetMobInfo", c.call("SetMobInfo", {"mob_id": api_id(s["mob_id"]), "column":
                                                                            {"column_name": col, "column_value": val}}))
                            if (r.get("body") or {}).get("mob_failure"):
                                raise LiveBinError(f"Avid did not set {col} of {s['name']}")
                    settle(1.0)
                except Exception as e:
                    why = f"{type(e).__name__}: {str(e)[:200]}"
                job.save(path, wait=not why)
                got = look(path)
        except (LiveBinError, WriteRefused) as e:
            why = why or str(e)
        except Exception as e:
            why = why or f"{type(e).__name__}: {str(e)[:200]}"
        for s in ss:
            was = before.get(s["mob_id"]) or (s["name"], s.get("was"))
            now = got.get(s["mob_id"])
            res.append({**{k: s[k] for k in ("bin", "name", "new_name", "color", "role")},
                        "ok": now == (s["new_name"], s["color"]), "backup": bk, "undo": {"name": was[0], "color": was[1]},
                        **({"problem": why} if why else {})})
        if why:
            break                               # Avid is not in the state we think it is: do not go on to the next bin
    return res


def _colors(path):
    s = binread.read_bin(path, with_media=False)
    if s.error:
        raise RuntimeError(f"cannot read {os.path.basename(path)}: {s.error}")
    return {norm_id(i.mob_id): (i.name, i.color) for i in s.items}


def label_sequences(project, show, last_change, finals=(), initials="", apply_=False):
    from . import confirm, writer
    from .guard import WriteRefused, check_write
    from .mcapi import MCAPI
    try:
        steps = label_plan(project, show, last_change, finals, initials)
    except (ValueError, RuntimeError) as e:
        return {"project": project, "ok": False, "refused": str(e)}
    changes = [{k: s[k] for k in ("bin", "name", "new_name", "color", "role")} for s in steps]
    if not apply_:
        return {"project": project, "mode": "plan only", "changes": changes}
    changed = confirm.changed_since_yes("label_sequences", project, {"changes": steps})
    if changed:
        return {"project": project, "ok": False, "refused": changed}
    root = proj.find_project(project)
    try:
        with writer.job("label_sequences", project):
            c = MCAPI(timeout=30.0)
            check_write(c, root)
            res = apply_labels(c, steps, root)
    except (WriteRefused, writer.WriterBusy) as e:
        return {"project": project, "ok": False, "refused": str(e)}
    return {"project": project, "ok": all(r["ok"] for r in res) and len(res) == len(steps), "changed": sum(r["ok"] for r in res),
            "planned": len(steps), "results": res}
