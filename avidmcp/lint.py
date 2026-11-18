"""bin_lint: check a project's bins against its bible. R0 — it reports and
proposes fixes as a plan; it never changes a bin.

Severity: error (will bite: broken refs, missing required bins)
          warn  (breaks a house rule)
          info  (worth knowing; no action required)
"""
import os, re, time
from collections import defaultdict

from . import binread, bible as biblemod, project as proj, store
from .paths import on_network, now as _now
import datetime as _dt

SEV_ORDER = {"error": 0, "warn": 1, "info": 2}
RECENT_H = 72   # a sequence touched this recently is a live cut


def _age_h(iso):
    try:
        return (_now() - _dt.datetime.fromisoformat(iso).timestamp()) / 3600
    except Exception:
        return 1e9
NEW_SUFFIX = re.compile(r"\.new\.\d+$")
TRANSCODE_SEQ = re.compile(r"\.(Transcoded|Consolidated)\.\d+$")


def _f(sev, rule, bin_, msg, item=None, fix=None):
    d = {"severity": sev, "rule": rule, "bin": bin_, "message": msg}
    if item:
        d["item"] = item
    if fix:
        d["proposed_fix"] = fix
    return d


def _bin_matches(bin_rel, needles):
    low = bin_rel.lower()
    return any(n.lower() in low for n in needles or [])


def _colour_meanings(b):
    cc = {k.lower(): str(v).lower() for k, v in (b.get("clip_colors") or {}).items() if k != "enforce"}
    return cc


# Linked (AMA) media Avid cannot play smoothly or at all on Mac. Harvested from "Finding Avid crash
# projects" (2026-09-24): a frozen Google Drive whoosh crashed Avid twice; a VP9 link stalled playback.
CLOUD_RX = re.compile(r"/Library/CloudStorage/|/Google ?Drive/|/GoogleDrive|/Dropbox/|/Mobile Documents/|/OneDrive", re.I)
AMA_OK = {"prores", "h264", "hevc", "dnxhd", "mpeg2video", "mjpeg", "rawvideo", "v210",
          "png", "tiff", "bmp", "gif", "targa", "jpeg2000"}  # stills link fine
_probe_cache = {}


def _video_codec(path):
    import subprocess
    try:
        st = os.stat(path)
    except OSError:
        return None
    k = (path, st.st_size, st.st_mtime)
    if k not in _probe_cache:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
        _probe_cache[k] = (r.stdout.strip().splitlines() or [""])[0].strip(",") if r.returncode == 0 else "unreadable"
    return _probe_cache[k]


def lint_project(project, include_trash=False):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    b = biblemod.load(name)
    if b is None:
        return {"project": name, "error": f"no bible: create {biblemod.path_for(name)}"}
    bins_cfg = b.get("bins") or {}
    naming = b.get("naming") or {}
    findings = []

    bins = proj.list_bins(root, include_trash=True)
    rels = {x["bin"] for x in bins}

    # --- bin tree -------------------------------------------------------
    missing_req = [r for r in bins_cfg.get("required") or [] if r not in rels]
    if len(missing_req) > 3:   # a project still being set up: one line, not a wall of errors
        findings.append(_f("error", "required_bin_missing", "(project)",
                           f"{len(missing_req)} of {len(bins_cfg.get('required'))} required bins are missing "
                           "(bin tree not set up to the bible yet)",
                           item=", ".join(os.path.basename(r) for r in missing_req[:6]) + (" ..." if len(missing_req) > 6 else ""),
                           fix="create the bin tree from the bible (Phase 2 can do this; for now by hand)"))
    else:
        for req in missing_req:
            findings.append(_f("error", "required_bin_missing", req, "required bin is missing",
                               fix=f"create bin '{req}' (Phase 2 can do this; for now by hand)"))
    known_loose = set(bins_cfg.get("known_loose") or [])
    required = set(bins_cfg.get("required") or [])
    prefix = bins_cfg.get("binrunner_prefix") or "BR "
    for x in bins:
        if x["trash"] or "/" in x["bin"]:
            continue
        from .aafexports import DEST as AAF_EXPORTS       # Binrunner's own bin for Avid's AAF-export copies
        if x["bin"] not in required and x["bin"] not in known_loose and not x["bin"].startswith(prefix) \
                and x["bin"] != AAF_EXPORTS:
            findings.append(_f("info", "unfiled_bin", x["bin"], "bin sits at the project root and is not in the bible"))
    trash = [x["bin"] for x in bins if x["trash"]]
    if trash:
        findings.append(_f("info", "trash_bins", "Trash", f"{len(trash)} bin(s) in the project Trash",
                           fix="empty the Trash when you are sure (Binrunner never deletes)"))
    # interrupted saves (decompiled 2026-11-17): Avid writes <bin>.wrt, deletes the .avb, renames the .wrt.
    # A crash, full disk or dropped share mid-save leaves the .wrt behind, sometimes with no .avb at all.
    for w in proj.list_stray_wrt(root, include_trash=include_trash):
        if proj.saving_now(w["path"]):
            continue                                   # Avid is saving it this minute
        where = f"{max(w['size'] // 1024, 1)} KB, {w['age_h']} h old"
        twin = " (a bin of that name sits in the Trash)" if any(
            x["trash"] and os.path.basename(x["bin"]) == os.path.basename(w["bin"]) for x in bins) else ""
        if w["bin_exists"]:
            findings.append(_f("warn", "stray_wrt", w["bin"],
                               f"a .wrt file sits beside the bin ({where}): residue of a bin save Avid never finished{twin}",
                               item=os.path.basename(w["wrt"]),
                               fix="confirm the bin opens and is current, then delete the .wrt by hand (it may be a "
                                   "partial or older save); Binrunner never deletes"))
        elif w["size"] == 0:
            findings.append(_f("warn", "stray_wrt", w["bin"],
                               f"an EMPTY .wrt file and no .avb ({w['age_h']} h old): a save died before writing a byte, "
                               f"or the bin was renamed/deleted afterwards; nothing in it to recover{twin}",
                               item=os.path.basename(w["wrt"]),
                               fix="if the bin should exist, restore it from the Attic (Bins/<name>/<name>.N); "
                                   "then delete the empty .wrt by hand"))
        else:
            findings.append(_f("error", "stray_wrt", w["bin"],
                               f"a .wrt file with NO .avb beside it ({where}): the save died between deleting the old "
                               f"bin and renaming the new one; the .wrt may be the only copy{twin}",
                               item=os.path.basename(w["wrt"]),
                               fix=f"with Avid closed, COPY it to another folder as '{os.path.basename(w['bin'])}.avb' "
                                   "and open the copy; check the Attic for the previous version too"))

    # --- container layer (AvidCore decompile, 2026-11-17 RE pass 2) -----
    from . import avb_container as ac
    heads = {x["bin"]: ac.check(x["path"]) for x in bins}
    for x in bins:
        h = heads[x["bin"]]
        if not h["ok"]:
            findings.append(_f("error", "bin_container_bad", x["bin"],
                               "Avid's own reader would refuse this file: " + "; ".join(h["problems"][:3]),
                               fix="restore the newest good version from the Attic (Bins/<name>/<name>.N)"))
            continue
        if h.get("large_bin"):
            findings.append(_f("warn", "bin_item_count", x["bin"],
                               f"{h['bin_items']} items: Avid saved it in the large-bin format, which Media Composer "
                               "before 6.5.1 cannot open", fix="split the bin (move old material to an archive bin)"))
        elif (h.get("bin_items") or 0) >= 24576:
            findings.append(_f("warn", "bin_item_count", x["bin"],
                               f"{h['bin_items']} items: at {ac.LARGE_BIN_OBJECTS} Avid switches the bin to the large-bin format",
                               fix="split the bin before it gets there"))
        if h.get("num_objects", 0) >= 1_000_000 and not x["trash"]:
            findings.append(_f("info", "bin_heavy", x["bin"],
                               f"{h['num_objects']:,} objects in {h.get('bin_items')} items ({x['size'] // 2**20} MB): "
                               "slow to open and save, and every save writes all of it again",
                               fix="move what nobody opens any more to an archive bin"))
        if not os.access(x["path"], os.W_OK) and not x["trash"]:
            findings.append(_f("warn", "bin_file_locked", x["bin"],
                               "the file is read-only: Avid opens it as a locked bin and changes will not be saved",
                               fix="clear the lock in Finder (Get Info > Locked) if the bin should be editable"))
    by_uid = {}
    for x in bins:
        u = heads[x["bin"]].get("bin_uid")
        if u:
            by_uid.setdefault(u, []).append(x)
    for u, xs in by_uid.items():
        if len(xs) < 2:
            continue
        live = [x for x in xs if not x["trash"]]
        names = ", ".join(x["bin"] for x in xs)
        sev = "error" if len(live) > 1 else "info"
        findings.append(_f(sev, "duplicate_bin_uid", live[0]["bin"] if live else xs[0]["bin"],
                           f"{len(xs)} bins carry the same bin ID ({u}): Avid treats them as one bin and refuses to open "
                           "the second while the first is open ('A copy named ... is already open'). Usually a Finder copy.",
                           item=names,
                           fix="keep the one in use; for the other, make a fresh bin in Avid and move its items there "
                               "(a new bin gets a new ID). Binrunner never deletes" if len(live) > 1 else
                               "harmless while the copy stays in the Trash; never restore it next to the original"))

    # --- read every bin once -------------------------------------------
    snaps, all_ids = {}, set()
    for x in bins:
        if x["trash"] and not include_trash:
            # still collect their mob ids: a sequence may legally point into them
            s = binread.read_bin(x["path"], with_media=False, with_refs=True)
            all_ids.update(s.all_mob_ids)
            continue
        s = binread.read_bin(x["path"], with_media=True, with_refs=True)
        if s.error:
            findings.append(_f("error", "bin_unreadable", x["bin"], s.error))
            continue
        snaps[x["bin"]] = s
        all_ids.update(s.all_mob_ids)

    seq_rx = re.compile(naming["sequence"]) if naming.get("sequence") else None
    junk_rx = [re.compile(j) for j in naming.get("sequence_junk_suffixes") or []]
    int_rx = re.compile(naming["interview"]) if naming.get("interview") else None
    ghost = (b.get("ghost_clips") or {}).get("name_pattern")
    ghost_rx = re.compile(ghost) if ghost else None
    cur_bin = bins_cfg.get("current_cut_bin")
    archive_like = ["OLD CUTS", "ARCHIVE", "ARCHIVAL"]
    meanings = _colour_meanings(b)
    missing_refs = defaultdict(list)
    seq_scope = naming.get("sequence_bins") or ["CUTS"]
    max_cur = bins_cfg.get("current_cut_max_sequences")

    # --- per bin ---------------------------------------------------------
    for rel, s in snaps.items():
        in_archive = _bin_matches(rel, archive_like)
        if not s.items:
            findings.append(_f("info", "empty_bin", rel, "bin is empty"))

        by_name = defaultdict(list)
        for it in s.items:
            if it.kind in ("clip", "sequence", "group"):
                by_name[it.name].append(it)
        dups = {nm: len(v) for nm, v in by_name.items() if len(v) > 1}
        if dups and not in_archive:
            ex = sorted(dups.items(), key=lambda kv: -kv[1])[:5]
            findings.append(_f("info", "duplicate_names", rel,
                               f"{len(dups)} name(s) used by more than one clip/sequence (finds and pulls get ambiguous)",
                               item="; ".join(f"{n} x{c}" for n, c in ex) + (" ..." if len(dups) > 5 else "")))

        seqs = [i for i in s.items if i.kind == "sequence"]
        junked = [it.name for it in seqs if not in_archive and any(r.search(it.name) for r in junk_rx)]
        if junked:
            findings.append(_f("warn", "sequence_junk_suffix", rel,
                               f"{len(junked)} sequence(s) carry an Avid duplicate/relink/consolidate suffix",
                               item=", ".join(sorted(junked)[:5]) + (" ..." if len(junked) > 5 else ""),
                               fix="rename the live cut to the next clean version name; move copies to OLD CUTS"))
        for it in seqs:
            base = it.name
            for r in junk_rx:
                base = r.sub("", base)
            if seq_rx and not in_archive and _bin_matches(rel, seq_scope) and not seq_rx.match(base):
                findings.append(_f("warn", "sequence_naming", rel, f"does not match {seq_rx.pattern}", item=it.name))
            for m in it.refs:
                if m not in all_ids:
                    missing_refs[m].append((rel, it.name, in_archive))
            col = meanings.get((it.color or "").lower(), "")
            if cur_bin and rel == cur_bin and "old" in col:
                findings.append(_f("warn", "old_cut_in_current", rel, "sequence is coloured as OLD but sits in CURRENT CUT",
                                   item=it.name, fix=f"move to {bins_cfg.get('old_cuts_bin') or 'OLD CUTS'}"))

        if cur_bin and rel == cur_bin and max_cur and len(seqs) > max_cur:
            ranked = sorted(seqs, key=lambda i: i.modified, reverse=True)
            keep, move = ranked[:max_cur], ranked[max_cur:]
            findings.append(_f("warn", "current_cut_crowded", rel,
                               f"{len(seqs)} sequences in CURRENT CUT (bible allows {max_cur}); newest kept: "
                               + ", ".join(k.name for k in keep),
                               fix=f"move to {bins_cfg.get('old_cuts_bin') or 'OLD CUTS'}: " + ", ".join(m.name for m in move)))

        if int_rx and "INTERVIEW" in rel.upper():
            bad = sorted({i.name for i in s.items if i.kind == "clip" and i.video_tracks
                          and not int_rx.match(NEW_SUFFIX.sub("", i.name))})
            if bad:
                findings.append(_f("warn", "interview_naming", rel,
                                   f"{len(bad)} interview clip name(s) break {int_rx.pattern}",
                                   item=", ".join(bad[:8]) + (" ..." if len(bad) > 8 else "")))

        if ghost_rx:
            names = {i.name for i in s.items if i.kind == "clip"}
            ghosts = [it.name for it in s.items if it.kind == "clip" and ghost_rx.search(it.name)
                      and (not it.media or ghost_rx.sub("", it.name) in names)]
            if ghosts:
                twins = sum(ghost_rx.sub("", g) in names for g in ghosts)
                findings.append(_f("warn", "ghost_clip", rel,
                                   f"{len(ghosts)} AAF ghost(s): media extension in the name"
                                   + (f", {twins} sitting beside the real clip of the same name" if twins else ", no media")
                                   + " (dragging the ghost cuts in media Avid can't find)",
                                   item=", ".join(sorted(ghosts)[:5]) + (" ..." if len(ghosts) > 5 else ""),
                                   fix="use the clip WITHOUT the extension; move the ghosts to an AAF GHOSTS bin"))

        offline_linked = [i.name for i in s.items if i.kind == "clip"
                          and any(m["kind"] == "linked" and m["exists"] is False for m in i.media)]
        if offline_linked:
            findings.append(_f("info", "linked_media_missing", rel,
                               f"{len(offline_linked)} linked clip(s) point at files that are not there "
                               "(see media_check for the full list)",
                               item=", ".join(offline_linked[:5]) + (" …" if len(offline_linked) > 5 else "")))

        cloud, bad_codec = [], []
        for it in s.items:
            if it.kind != "clip":
                continue
            for m in it.media:
                if m["kind"] != "linked" or not m.get("path"):
                    continue
                if CLOUD_RX.search(m["path"]):
                    cloud.append(f"{it.name} -> {m['path']}")
                elif m.get("exists") and not in_archive and os.path.isfile(m["path"]):
                    c = _video_codec(m["path"])
                    if c and (c not in AMA_OK or m["path"].lower().endswith((".webm", ".mkv"))):
                        bad_codec.append(f"{it.name} ({c})")
        if cloud:
            findings.append(_f("error", "linked_media_cloud", rel,
                               f"{len(cloud)} clip(s) link media inside a cloud-sync folder (a frozen/online-only "
                               "file can hang or crash Avid)", item="; ".join(cloud[:4]) + (" ..." if len(cloud) > 4 else ""),
                               fix="copy the files to the media drive and relink, or transcode to managed media"))
        # --- sequences: what the cut plays (incident 2026-09-11: Avid throws 'CH Init failed' on a
        # linked file that moved, instead of showing it offline; render/consolidate abort there)
        hit = []
        for it in seqs:
            dead = sorted({m["path"] for m in it.media if m.get("exists") is False})
            if dead:
                hit.append((it, dead))
        if hit:
            # in OLD CUTS-type bins only the newest sequence counts as live (the editor's just-superseded version);
            # a consolidate/relink pass re-stamps every old copy and must not fire 24 errors
            newest = max(seqs, key=lambda q: q.modified).mob_id if seqs else None
            recent = [it for it, _ in hit if _age_h(it.modified) <= RECENT_H
                      and (not in_archive or it.mob_id == newest)]
            files = sorted({os.path.basename(p) for _, d in hit for p in d})
            lead = max(hit, key=lambda x: x[0].modified)
            findings.append(_f("error" if recent else "warn", "sequence_linked_media_missing", rel,
                               f"{len(hit)} sequence(s) play {len(files)} linked file(s) that are not there"
                               + (f" — incl. {len(recent)} worked on in the last {RECENT_H} h" if recent else "")
                               + " (Avid throws 'CH Init failed' there instead of showing offline; renders abort)",
                               item=f"{lead[0].name}: " + "; ".join(files[:5]) + (" ..." if len(files) > 5 else ""),
                               fix="relink the MASTER clips (not the sequence) to the files' new folder"))
        # network volumes (incident 2026-09-18: export crashed when the NAS dropped mid-export)
        net = sorted({f"{it.name} -> {m['path']}" for it in s.items for m in it.media
                      if m.get("kind") == "linked" and m.get("path") and on_network(m["path"])})
        if net and not in_archive:
            findings.append(_f("error", "linked_media_network", rel,
                               f"{len(net)} clip/sequence link(s) to media on a network share (an export or render "
                               "crashes if the share drops)", item="; ".join(net[:4]) + (" ..." if len(net) > 4 else ""),
                               fix="copy the files to the local media drive and relink"))
        # stray marks on music masters (2026-11-02: an Inpoints group of marked masters is silently out of sync)
        if _bin_matches(rel, ["MUSIC"]):
            marked = sorted(i.name for i in s.items if i.kind == "clip" and i.mark_in is not None)
            if marked:
                findings.append(_f("info", "music_marks", rel,
                                   f"{len(marked)} music master(s) carry a Mark IN (grouping them by In-points "
                                   "would be out of sync; group_pair uses fresh subclips, so it is safe)",
                                   item=", ".join(marked[:6]) + (" ..." if len(marked) > 6 else ""),
                                   fix="clear marks on masters before any manual Group Clips"))
            # import gate (the editor 2026-11-16): every music file must be in the music registry, confirmed, before it is
            # cut with; clip names from import are not titles. Source file = the clip's original/linked file.
            from . import musicreg
            reg = musicreg.load()
            unreg, unconf = [], []
            for i in s.items:
                if i.kind != "clip":
                    continue
                files = [m.get("path") for m in i.media if m.get("kind") in ("source_file", "linked") and m.get("path")]
                if not files:
                    continue
                e = reg.get(musicreg.key(files[0]))
                if e is None:
                    unreg.append(os.path.basename(files[0]))
                elif e.get("status") != "confirmed":
                    unconf.append(os.path.basename(files[0]))
            unreg, unconf = sorted(set(unreg)), sorted(set(unconf))
            if unreg or unconf:
                findings.append(_f("warn", "music_unregistered", rel,
                                   f"{len(unreg)} music file(s) not in the music registry, {len(unconf)} with an unconfirmed "
                                   "title (cue sheets would show file names or guesses)",
                                   item=", ".join((unreg + unconf)[:6]) + (" ..." if len(unreg + unconf) > 6 else ""),
                                   fix="music_registry action='reconcile' (proposes titles), then 'set' / 'confirm'"))
        # leftovers of a sequence transcode/consolidate (2026-09-11: ~430 partial .new.NN in CURRENT CUT)
        if _bin_matches(rel, seq_scope) and not in_archive:
            used = {m for q in seqs for m in q.refs}   # a consolidated cut PLAYS its .new.NN masters: not dead weight
            left = [i.name for i in s.items if i.kind == "clip" and NEW_SUFFIX.search(i.name) and i.mob_id not in used]
            tseq = [i.name for i in seqs if TRANSCODE_SEQ.search(i.name)]
            if len(left) >= 5 or len(tseq) >= 2:
                findings.append(_f("warn", "transcode_leftovers", rel,
                                   f"{len(left)} '.new.NN' clip(s) and {len(tseq)} transcoded/consolidated "
                                   "sequence copies in a cuts bin (dead weight from a consolidate/transcode run)",
                                   item=", ".join((tseq + left)[:6]) + (" ..." if len(left) + len(tseq) > 6 else ""),
                                   fix="move them to an OLD/ARCHIVE bin once the cut is verified"))

        if bad_codec:
            findings.append(_f("warn", "linked_media_codec", rel,
                               f"{len(bad_codec)} linked clip(s) use a codec Avid plays badly or not at all",
                               item=", ".join(bad_codec[:6]) + (" ..." if len(bad_codec) > 6 else ""),
                               fix="transcode to DNxHR/ProRes (managed) before cutting with them"))

    for mid, uses in missing_refs.items():
        live = [u for u in uses if not u[2]]
        seqs_ = sorted({f"{u[1]} [{u[0].split('/')[-1]}]" for u in uses})
        findings.append(_f("error" if live else "warn", "missing_source_mob",
                           ", ".join(sorted({u[0] for u in uses})),
                           f"source mob {mid[-35:]} is in NO bin but {len(seqs_)} sequence(s) use it "
                           "(Avid 'DoComp missing mob' risk: playback can stall on those cuts)",
                           item="; ".join(seqs_[:6]) + (" ..." if len(seqs_) > 6 else ""),
                           fix="find the master in an old/Trash bin or re-import it; or rebuild the segment"))

    findings.sort(key=lambda f: (SEV_ORDER[f["severity"]], f["rule"], f["bin"]))
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in SEV_ORDER}
    out = {"project": name, "bible": biblemod.path_for(name), "counts": counts,
           "bins_checked": len(snaps), "findings": findings, "seconds": round(time.time() - t0, 1)}
    con = store.connect()
    store.log_run(con, "bin_lint", name, t0, counts["error"] == 0,
                  f"{counts['error']} errors, {counts['warn']} warnings, {counts['info']} info", out)
    return out
