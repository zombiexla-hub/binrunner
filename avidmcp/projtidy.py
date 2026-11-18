"""project_tidy: put a project's bins in order (the editor 2026-11-12).

Rules (the editor): the CURRENT CUT bin holds only the current cut; old cuts live in OLD CUTS; the cut's decomposed /
support clips go to their own bin next to it ('<cut bin> - SOURCES'). Loose root bins are filed into the
archive folder; empty bins and Binrunner's own test bins go to a '_BINRUNNER' folder. Binrunner never deletes.

Two kinds of step:
  items  - Avid's MoveBinItems (Avid open, writer lock, sandbox/export guard). Same mob ids, nothing duplicated.
           Every move: both bins backed up, closed to flush, then verified from the bin FILES; for the cut bin also
           that the live cut still resolves every source (Avid keeps hidden copies of what a sequence uses).
  files  - moving whole .avb files between project folders. Only with Avid NOT running (Avid caches the bin tree).
plan (apply=False) is read-only and is what the editor reviews.
"""
import datetime as dt, glob, os, shutil, time

from . import binread, project as proj, store
from .mobid import api_id, norm_id

SOURCES_SUFFIX = " - SOURCES"
BR_FOLDER = "_BINRUNNER"


def _items(path):
    s = binread.read_bin(path, with_media=False)
    return {norm_id(i.mob_id): (i.name, i.kind, i.modified or "") for i in s.items}


def _bins(root):
    return proj.list_bins(root, include_trash=True)


def _find(bins, needle, folder_hint=None):
    hits = [b for b in bins if not b["trash"] and needle.lower() in os.path.basename(b["bin"]).lower()
            and not os.path.basename(b["bin"]).endswith(SOURCES_SUFFIX)       # 'CURRENT CUT - SOURCES' is not the cut bin
            and (folder_hint is None or folder_hint.lower() in b["folder"].lower())]
    return hits[0] if len(hits) == 1 else None


def plan(project, old_cuts_from=(), file_into_archive=(), keep_root=(), archive_folder_hint="ARCHIVAL"):
    """Read-only. -> {'items': [steps], 'files': [steps], 'notes': [...]}"""
    root = proj.find_project(project)
    bins = _bins(root)
    steps, files, notes = [], [], []
    cur = _find(bins, "CURRENT CUT", "CUTS")
    old = _find(bins, "OLD CUT", "CUTS")
    if not cur or not old:
        return {"project": os.path.basename(root), "error": "could not find exactly one CURRENT CUT and one OLD CUTS bin"}
    it = _items(cur["path"])
    seqs = sorted(((v[2], m) for m, v in it.items() if v[1] == "sequence"), reverse=True)
    live = seqs[0][1] if seqs else None
    others_seq = [m for _, m in seqs[1:]]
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
        empty = not _items(b["path"])
        br_test = name.startswith(("BR_SPIKE", "BR TEST", "BR GROUPS 2611", "BR ONLINE SPIKE", "BR MULTICAM", "BR GROUPS MC", "BR PULLS"))
        if (empty or br_test) and name not in keep_root and b["path"] != cur["path"]:
            files.append({"what": "empty bin" if empty else "Binrunner test bin", "bin": b["bin"], "to_folder": BR_FOLDER})
    return {"project": os.path.basename(root), "live_cut": it[live][0] if live else None, "items": steps,
            "files": files, "notes": notes}


def _move(c, root, src_rel, dest_rel, mob_ids, create=False, check_cut=None):
    src = os.path.join(root, src_rel + ".avb")
    dest = os.path.join(root, dest_rel + ".avb")
    rc = {"from": src_rel, "to": dest_rel, "count": len(mob_ids), "notes": []}
    if not os.path.exists(dest):
        if not create:
            return {**rc, "ok": False, "summary": f"{dest_rel} does not exist"}
        c.call("CreateBin", {"folder_path": os.path.dirname(dest_rel), "bin_name": os.path.basename(dest_rel), "option": "FloatBin"})
        for _ in range(12):
            time.sleep(1.0)
            if os.path.exists(dest):
                break
        if not os.path.exists(dest):
            return {**rc, "ok": False, "summary": f"could not create {dest_rel}"}
        rc["created"] = True
    bk = os.path.expanduser(f"~/.binrunner/backups/project_tidy/{dt.datetime.now():%y%m%d-%H%M%S}")
    os.makedirs(bk, exist_ok=True)
    for p in (src, dest):
        shutil.copy2(p, os.path.join(bk, os.path.basename(p)))
    rc["backup"] = bk
    before, dest_before = _items(src), _items(dest)
    clash = [m for m in mob_ids if m in dest_before]
    if clash:
        # Avid answers a move into a bin that already holds the mob with a NEW mob '<name>.AutoCopy.NN' (seen 11-13)
        return {**rc, "ok": False, "clash": len(clash),
                "summary": f"{len(clash)} item(s) already in {dest_rel}: Avid would make .AutoCopy duplicates; not moved"}
    for p in (src, dest):
        try:
            c.call("CloseBin", {"bin_path": p}); time.sleep(1.0)
        except Exception:
            pass
        c.call("OpenBin", {"bin_path": p, "read_only": False}); time.sleep(2.0)
    mt = {p: os.path.getmtime(p) for p in (src, dest)}
    ids = [api_id(m) for m in mob_ids]
    for i in range(0, len(ids), 100):                       # batches: one huge request is a long Avid stall
        r = c.call("MoveBinItems", {"source_bin_path": src, "destination_bin_path": dest, "mob_id": ids[i:i + 100]})
        rc.setdefault("api", []).append((r.get("header") or {}).get("status"))
        time.sleep(1.0)
    for p in (src, dest):
        try:
            c.call("CloseBin", {"bin_path": p}); time.sleep(2.0)
        except Exception as e:
            rc["notes"].append(f"close {os.path.basename(p)}: {type(e).__name__}")
    rc["flushed"] = all(os.path.getmtime(p) != mt[p] for p in (src, dest))
    after, dest_after = _items(src), _items(dest)
    want = set(mob_ids)
    bad = [f"{before[m][0]} still in {src_rel}" for m in want if m in after][:5]
    bad += [f"{before[m][0]} missing from {dest_rel}" for m in want if m not in dest_after][:5]
    # Avid re-stamps 'modified' on every item when it saves a bin: compare name + kind only
    kept = {m: v[:2] for m, v in before.items() if m not in want}
    if {m: (after.get(m) or (None, None))[:2] for m in kept} != kept:
        bad.append(f"other items in {src_rel} changed")
    if any(m not in dest_after for m in dest_before):
        bad.append(f"items that were in {dest_rel} are gone")
    extra = [dest_after[m][0] for m in dest_after if m not in dest_before and m not in want]
    if extra:
        bad.append(f"Avid added {len(extra)} unexpected item(s) to {dest_rel}: {extra[:3]}")
    if check_cut:
        from .cutwalk import walk
        w = walk(src, check_cut)
        miss = sum(1 for s in w["sources"].values() if s.get("missing_mob"))
        rc["cut_sources_missing"] = miss
        if miss:
            bad.append(f"the live cut lost {miss} source(s)")
    ok = not bad and rc["flushed"]
    rc.update(ok=ok, problems=bad,
              undo={"tool": "MoveBinItems", "source_bin_path": dest, "destination_bin_path": src, "mob_id": ids},
              summary=(f"moved {len(want)} item(s) {src_rel} -> {dest_rel}" if ok
                       else f"NOT verified: {'; '.join(bad) or 'bins did not flush'} (backup {bk})"))
    return rc


def _avid_running():
    import subprocess
    return subprocess.run(["pgrep", "-x", "AvidMediaComposer"], capture_output=True).returncode == 0


def project_tidy(project, apply_=False, stage="items", **rules):
    """stage='items': MoveBinItems steps (Avid open). stage='files': whole-bin moves (Avid closed). plan when not apply_."""
    t0 = time.time()
    p = plan(project, **rules)
    if "error" in p or not apply_:
        return {**p, "mode": "plan only" if not apply_ else "refused"}
    root = proj.find_project(project)
    name = os.path.basename(root)
    done = []
    if stage == "items":
        from .mcapi import MCAPI
        from .guard import check_write, WriteRefused
        from . import writer
        c = MCAPI(timeout=30.0)
        try:
            pp = check_write(c)
        except WriteRefused as e:
            return {"project": name, "ok": False, "refused": str(e)}
        if os.path.basename(os.path.normpath(pp)) != name:
            return {"project": name, "ok": False, "refused": f"open project is not {name!r}"}
        cur_rel = next((s["from"] for s in p["items"] if "CURRENT CUT" in s["from"]), None)
        live_id = None
        if cur_rel:
            it = _items(os.path.join(root, cur_rel + ".avb"))
            live_id = next((m for m, v in it.items() if v[0] == p["live_cut"]), None)
        with writer.job("project_tidy", name):
            for s in p["items"]:
                done.append(_move(c, root, s["from"], s["to"], s["mob_ids"], create=s.get("create", False),
                                  check_cut=live_id if s["from"] == cur_rel else None))
                if not done[-1]["ok"]:
                    break                                       # stop at the first unverified move
    elif stage == "files":
        if _avid_running():
            return {"project": name, "ok": False, "refused": "Avid is running: whole-bin moves need Avid closed"}
        bk = os.path.expanduser(f"~/.binrunner/backups/project_tidy/{dt.datetime.now():%y%m%d-%H%M%S}_files")
        for f in p["files"]:
            src = os.path.join(root, f["bin"] + ".avb")
            dd = os.path.join(root, f["to_folder"])
            os.makedirs(dd, exist_ok=True)
            dst = os.path.join(dd, os.path.basename(src))
            if os.path.exists(dst):
                done.append({**f, "ok": False, "summary": "a bin with that name is already there"})
                continue
            os.makedirs(bk, exist_ok=True)
            shutil.copy2(src, os.path.join(bk, os.path.basename(src)))
            os.rename(src, dst)
            done.append({**f, "ok": os.path.exists(dst) and not os.path.exists(src), "undo": {"move": dst, "back_to": src}})
    ok = all(d["ok"] for d in done)
    store.log_run(store.connect(), "project_tidy", name, t0, ok, f"{stage}: {sum(d['ok'] for d in done)}/{len(done)} steps", {})
    return {"project": name, "stage": stage, "ok": ok, "steps": done, "seconds": round(time.time() - t0, 1)}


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


def label_plan(project, show, last_change, finals=(), initials="LG"):
    """Read-only. last_change: 'YYMMDD' of the current cut's last real change. -> [{bin, mob_id, name, new_name, color}]"""
    import re
    root = proj.find_project(project)
    bins = _bins(root)
    cur = _find(bins, "CURRENT CUT", "CUTS")
    out = []
    for b in bins:
        if b["trash"] or b["bin"].split(os.sep)[0] in SKIP_FOLDERS:
            continue
        for it in binread.read_bin(b["path"], with_media=False).items:
            if it.kind != "sequence":
                continue
            n = it.name
            if b["path"] == cur["path"]:
                role, new = "current", f"{show}_{last_change}_{initials}"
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


def apply_labels(c, steps):
    """c = MCAPI client; caller holds the writer lock + write guard. Verified from the bin files after close."""
    res = []
    by_bin = {}
    for s in steps:
        by_bin.setdefault(s["path"], []).append(s)
    for path, ss in by_bin.items():
        bk = os.path.expanduser(f"~/.binrunner/backups/labels/{dt.datetime.now():%y%m%d-%H%M%S}")
        os.makedirs(bk, exist_ok=True)
        shutil.copy2(path, os.path.join(bk, os.path.basename(path)))
        try:
            c.call("CloseBin", {"bin_path": path}); time.sleep(1.0)
        except Exception:
            pass
        c.call("OpenBin", {"bin_path": path, "read_only": False}); time.sleep(2.0)
        for s in ss:
            c.call("SetMobInfo", {"mob_id": api_id(s["mob_id"]), "column": {"column_name": "Color", "column_value": s["color"]}})
            if s["new_name"] != s["name"]:
                c.call("SetMobInfo", {"mob_id": api_id(s["mob_id"]), "column": {"column_name": "Name", "column_value": s["new_name"]}})
        c.call("CloseBin", {"bin_path": path}); time.sleep(2.0)
        got = {norm_id(i.mob_id): (i.name, (i.color or "").lower()) for i in binread.read_bin(path, with_media=False).items}
        for s in ss:
            ok = got.get(s["mob_id"]) == (s["new_name"], s["color"])
            res.append({**{k: s[k] for k in ("bin", "name", "new_name", "color", "role")}, "ok": ok, "backup": bk,
                        "undo": {"name": s["name"], "color": s["was"]}})
    return res
