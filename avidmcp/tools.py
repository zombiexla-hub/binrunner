"""Phase 1 (Night AE) read tools. All R0: they read, they never write to Avid.

Plain functions returning JSON-able dicts; server.py exposes them over MCP.
"""
import os, re, time

from . import binread, mediaindex, paths, project as proj, sense, store
from . import bible as biblemod


def status():
    st = sense.sense()
    from . import writer
    from . import compat
    return {"avid": st.to_dict(), "compat": compat.check(), "writer": writer.status(), "store": store.DB,
            "bible_dir": biblemod.BIBLE_DIR, "projects": [p["name"] for p in proj.list_projects()]}


def list_projects():
    return proj.list_projects()


def list_bins(project, include_trash=False):
    root = proj.find_project(project)
    return {"project": os.path.basename(root),
            "bins": [{k: b[k] for k in ("bin", "size", "trash")} for b in proj.list_bins(root, include_trash)]}


def read_bin(project, bin_name, kinds=None, with_media=False, limit=500):
    path = proj.resolve_bin(project, bin_name)
    snap = binread.read_bin(path, with_media=with_media)
    d = snap.to_dict()
    items = d.pop("items")
    if kinds:
        items = [i for i in items if i["kind"] in kinds]
    d["items"] = items[:limit]
    d["truncated"] = len(items) > limit
    return d


def where_is(project, query, regex=False, include_trash=False):
    """Which bin(s) hold a clip/sequence whose name matches `query`."""
    root = proj.find_project(project)
    rx = re.compile(query if regex else re.escape(query), re.I)
    hits = []
    for b in proj.list_bins(root, include_trash):
        snap = binread.read_bin(b["path"], with_media=False)
        for it in snap.items:
            if rx.search(it.name):
                hits.append({"name": it.name, "kind": it.kind, "bin": b["bin"], "modified": it.modified})
    return {"project": os.path.basename(root), "query": query, "hits": hits}


def _diff(old_items, new_items):
    o = {i["mob_id"]: i for i in old_items}
    n = {i["mob_id"]: i for i in new_items}
    added = [n[k] for k in n.keys() - o.keys()]
    removed = [o[k] for k in o.keys() - n.keys()]
    changed = []
    for k in n.keys() & o.keys():
        a, b = o[k], n[k]
        what = [f for f in ("name", "modified", "length", "color") if a.get(f) != b.get(f)]
        if what:
            changed.append({"name": b["name"], "kind": b["kind"], "fields": what,
                            "was": {f: a.get(f) for f in what}, "now": {f: b.get(f) for f in what}})
    brief = lambda i: {"name": i["name"], "kind": i["kind"]}
    return {"added": [brief(i) for i in added], "removed": [brief(i) for i in removed], "changed": changed}


def what_changed(project, include_trash=False):
    """Snapshot every bin; report what changed since the previous snapshot.
    The first run only records a baseline."""
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    con = store.connect()
    report, baseline, errors = [], 0, []
    current, fresh = set(), {}
    for b in proj.list_bins(root, include_trash):
        current.add(b["path"])
        snap = binread.read_bin(b["path"], with_media=False)
        if snap.error:
            errors.append({"bin": b["bin"], "error": snap.error}); continue
        prev = store.snapshots_for(con, b["path"], limit=1)
        new = store.save_snapshot(con, name, snap)
        if not prev or prev[0][1].get("gone"):
            baseline += 1
            fresh[b["bin"]] = {i.mob_id for i in snap.items}
            continue
        if not new:
            continue
        d = _diff(prev[0][1]["items"], snap.to_dict()["items"])
        if any(d.values()):
            report.append({"bin": b["bin"], "since": prev[0][0], **d})
    # Bins that vanished. Each is reported ONCE (a 'gone' tombstone stops repeat alarms), and a bin that
    # merely moved or was renamed (most of its clips now sit in a bin seen for the first time) is not a loss.
    # A bin Avid is saving this minute is not a loss either: it writes <bin>.wrt, deletes the .avb, then
    # renames, so the .avb is briefly absent (decompiled 2026-11-17). Such a bin keeps its snapshot history.
    gone, moved, emptied, saving = [], [], [], []
    for p in sorted(store.live_bin_paths(con, name) - current):
        if not os.path.dirname(p).startswith(root):
            continue
        if proj.saving_now(p):
            saving.append(os.path.relpath(p, root)[:-4])
            continue
        last = store.snapshots_for(con, p, limit=1)
        ids = {i["mob_id"] for i in (last[0][1].get("items") or [])} if last else set()
        store.mark_gone(con, name, p)
        rel = os.path.relpath(p, root)[:-4] if p.endswith(".avb") else os.path.relpath(p, root)
        best = max(((len(ids & v) / max(1, min(len(ids), len(v))), k) for k, v in fresh.items()), default=(0, None))
        if not ids:
            emptied.append(rel)
        elif best[0] >= 0.6:
            moved.append({"from": rel, "to": best[1], "shared": round(best[0], 2)})
        else:
            gone.append(rel)
    out = {"project": name, "changed_bins": report, "new_baselines": baseline,
           "bins_gone": gone, "bins_moved": moved, "empty_bins_gone": emptied, "bins_saving": saving,
           "errors": errors, "seconds": round(time.time() - t0, 1)}
    store.log_run(con, "what_changed", name, t0, not errors, f"{len(report)} bins changed", out)
    return out


def media_check(project, bin_name=None, rescan=True, include_trash=False, list_limit=50):
    """Online/offline audit for clips: linked files by path, managed MXF via the
    UMID index. Problems first. R0: reads bins + MXF headers only."""
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    con = store.connect()
    idx_info = mediaindex.build(con) if rescan else None
    idx = mediaindex.lookup(con)
    bins = [{"path": proj.resolve_bin(root, bin_name), "bin": bin_name}] if bin_name \
        else proj.list_bins(root, include_trash)
    per_bin, offline, vols = [], [], {}
    tot = {"clips": 0, "online": 0, "offline": 0, "unknown": 0}
    for b in bins:
        snap = binread.read_bin(b["path"], with_media=True)
        c = {"clips": 0, "online": 0, "offline": 0, "unknown": 0}
        for it in snap.items:
            if it.kind != "clip":
                continue
            c["clips"] += 1
            states = []
            for m in it.media:
                if m["kind"] == "linked":
                    states.append(m["exists"])
                elif m["kind"] == "managed":
                    states.append(mediaindex.umid_key(m["media_mob_id"]) in idx or bool(paths.assume_present_roots()))
                vol = paths.volume_of(m.get("path") or "") if m["kind"] == "linked" else (m.get("volume") or None)
                if vol:
                    vols[vol] = vols.get(vol, 0) + 1
            if not states:
                c["unknown"] += 1
            elif all(states):
                c["online"] += 1
            else:
                c["offline"] += 1
                src = next((m["path"] for m in it.media if m.get("path")), "")
                offline.append({"bin": b["bin"], "name": it.name, "source": src, "mob_id": it.mob_id})
        for k in tot:
            tot[k] += c[k]
        if c["clips"]:
            per_bin.append({"bin": b["bin"], **c})
    per_bin.sort(key=lambda r: -r["offline"])
    volumes = [{"volume": v, "refs": n, "mounted": os.path.ismount(os.path.join("/Volumes", v))}
               for v, n in sorted(vols.items(), key=lambda kv: -kv[1])]
    out = {"project": name, "totals": tot, "bins": per_bin, "volumes": volumes,
           "offline": offline[:list_limit], "offline_listed": min(len(offline), list_limit),
           "offline_ids": sorted({o["mob_id"] for o in offline}),
           "mxf_index": idx_info, "seconds": round(time.time() - t0, 1)}
    store.log_run(con, "media_check", name, t0, True, f"{tot['offline']} offline of {tot['clips']}", out)
    return out


def bible_show(project):
    name = os.path.basename(proj.find_project(project))
    b = biblemod.load(name)
    return {"project": name, "path": biblemod.path_for(name), "bible": b,
            "note": None if b else "no bible yet for this project"}


def open_bins(resolve_paths=True):
    """Bins open in the live Avid session (window list; path-probe only to break name ties)."""
    from .mcapi import MCAPI
    from . import openbins
    st = sense.sense()
    if not st.api_answering:
        return {"ok": False, "avid": st.to_dict(), "note": "API not answering (Avid closed, at Select Project, or a dialog is open)"}
    c = MCAPI(timeout=4.0)
    pdir = st.project_path.rstrip("/")
    bins = openbins.open_bins(c, pdir) if resolve_paths else [
        {"bin": k, **v} for k, v in openbins.window_bins(c).items()]
    return {"ok": True, "project": st.project_name, "count": len(bins),
            "unsaved": [b["bin"] for b in bins if b.get("unsaved")], "bins": bins}


def _pair_cached(po, pi, rate):
    """pairs.check_pair, memoised on both files' size+mtime (unchanged pairs are not re-measured nightly)."""
    import json as _j
    from . import pairs
    try:
        a, b = os.stat(po), os.stat(pi)
        key = f"{po}|{a.st_size}|{a.st_mtime}|{pi}|{b.st_size}|{b.st_mtime}|{rate}"
    except OSError:
        return pairs.check_pair(po, pi, rate)
    con = store.connect()
    r = con.execute("SELECT body FROM pair_cache WHERE key=?", (key,)).fetchone()
    if r:
        return _j.loads(r[0])
    res = pairs.check_pair(po, pi, rate)
    con.execute("INSERT OR REPLACE INTO pair_cache(key, body) VALUES(?,?)", (key, _j.dumps(res)))
    con.commit()
    return res


def pair_check(project, bin_name="MUSIC", rescan=False):
    """Find original + instrumental pairs in a bin and measure their sync (R0, confidence-gated)."""
    from . import pairs
    if rescan:
        mediaindex.build()
    lk = mediaindex.lookup()
    r = read_bin(project, bin_name, kinds=["clip"], with_media=True, limit=5000)
    audio = [i for i in r.get("items", []) if i.get("audio_tracks") and not i.get("video_tracks")]
    found, orphans = pairs.find_pairs(audio)
    out = []
    for orig, insts in found:
        po, ko = pairs.audio_path(orig, lk)
        for inst in insts:
            pi, ki = pairs.audio_path(inst, lk)
            row = {"original": orig["name"], "instrumental": inst["name"]}
            if not (po and pi):
                row.update(verdict="OFFLINE", reasons=[f"no playable media for {'original' if not po else 'instrumental'}"])
            else:
                try:
                    row.update(_pair_cached(po, pi, float(orig.get("edit_rate") or 25)), media=[ko, ki])
                except Exception as e:
                    row.update(verdict="ERROR", reasons=[str(e)[:200]])
            out.append(row)
    order = {"REVIEW": 0, "OFFLINE": 1, "ERROR": 2, "READY": 3}
    out.sort(key=lambda x: order.get(x["verdict"], 9))
    return {"project": project, "bin": r.get("bin", bin_name), "pairs": len(out),
            "ready": sum(x["verdict"] == "READY" for x in out),
            "in_sync_by_timecode": [x["original"] for x in out if x.get("verdict") == "READY" and abs(x.get("offset_s", 1)) < 0.02],
            "need_offset": [{"original": x["original"], "instrumental": x["instrumental"], "offset_s": x["offset_s"]}
                            for x in out if x.get("verdict") == "READY" and abs(x.get("offset_s", 0)) >= 0.02],
            "unpaired_instrumentals": orphans, "results": out}
