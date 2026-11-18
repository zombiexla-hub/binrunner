"""conform_check (Phase 3, R0): can this cut be onlined and delivered as it stands?

The online-conform job (offline, uprez, relink), as a report. For every source the cut plays:
  BLOCK  offline: managed MXF not on any mounted volume, or a linked file missing / on a network share
  WARN   placeholder (listed in ~/.binrunner/placeholders.json; never deliver from it)
         low-res video: below the bible raster (DNx LB 640x360 still proxies, social pulls)
         foreign codec on a LINKED (AMA) video clip: long-GOP h264/hevc/vp9... plays, but onlines badly
         linked clip whose frame rate differs from the sequence
  INFO   original source file gone: the clip plays (its MXF is online) but can't be re-consolidated or upreszed
Plus a relink list: offline sources with same-name candidates on local volumes (never the NAS).
Reads a private bin copy + MXF headers; writes only the report file (~/.binrunner/reports/<project>/).
"""
import datetime as dt, json, os, subprocess, time

from . import bible as biblemod, mediaindex, paths, project as proj, store
from .cutwalk import walk, source_files, per_source, nfc
from .output import find_sequence, fps_of, frames_to_tc

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
PLACEHOLDERS = os.path.expanduser("~/.binrunner/placeholders.json")
EDIT_CODECS = {"prores", "dnxhd", "dnxhr", "rawvideo", "v210", "qtrle", "png", "mjpeg"}   # online-safe
VIDEO_EXT = (".mov", ".mxf", ".mp4", ".m4v", ".mkv", ".webm", ".avi", ".mts")
STILL_EXT = (".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".psd", ".gif")


def _placeholders():
    try:
        return {nfc(x["path"]) for x in json.load(open(PLACEHOLDERS)) if isinstance(x, dict) and x.get("path")}
    except (OSError, ValueError):
        return set()


_probe_cache = {}


def probe(path):
    """codec, width, height, fps of the first video stream (None if none / unreadable). Local paths only."""
    if path in _probe_cache:
        return _probe_cache[path]
    out = None
    if path and not paths.is_denied(path) and not paths.on_network(path) and os.path.exists(path):
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=codec_name,width,height,r_frame_rate", "-of", "json", path],
                               capture_output=True, text=True, timeout=30)
            st = (json.loads(r.stdout or "{}").get("streams") or [None])[0]
            if st:
                fr = st.get("r_frame_rate") or "0/1"
                a, b = (fr.split("/") + ["1"])[:2]
                out = {"codec": st.get("codec_name"), "width": st.get("width"), "height": st.get("height"),
                       "fps": round(float(a) / float(b or 1), 3) if float(b or 1) else 0}
        except (subprocess.SubprocessError, ValueError, OSError):
            out = None
    _probe_cache[path] = out
    return out


def mxf_lookup_all(con):
    """material-hex -> every indexed MXF holding it (a consolidated clip = one MXF per track: V01, A01, A02)."""
    out = {}
    for path, umids in con.execute("SELECT path, umids FROM mxf_index"):
        for u in (umids or "").split():
            out.setdefault(u, []).append(path)
    return out


def _video_mxf(paths_):
    """Prefer the picture file: Avid names it V01.* (audio = A01.*)."""
    vs = [p for p in paths_ if os.path.basename(p).upper().startswith("V")]
    return (vs or paths_ or [None])[0]


def _raster(name):
    fmt = ((biblemod.load(name) or {}).get("show") or {}).get("format") or {}
    try:
        w, h = str(fmt.get("raster") or "1920x1080").lower().split("x")
        return int(w), int(h)
    except ValueError:
        return 1920, 1080


def _local_index(volumes):
    """basename (NFC, lower) -> [paths] on the given local volumes. Never walks a denied/network volume."""
    idx = {}
    for v in volumes:
        root = os.path.join("/Volumes", v)
        if paths.is_denied(root) or paths.on_network(root) or not os.path.isdir(root):
            continue
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("Avid MediaFiles", "OMFI MediaFiles")]
            for fn in files:
                if not fn.startswith("._"):
                    idx.setdefault(nfc(fn).lower(), []).append(os.path.join(d, fn))
    return idx


def check(walked, mxf_idx, raster, seq_fps, placeholders, nominal, tc0=0, local_idx=None):
    """Pure core (testable without bins): findings + per-source rows."""
    agg = per_source(walked, nominal)
    rows, findings = [], []
    for mid, a in sorted(agg.items(), key=lambda kv: kv[1]["first_rec"]):
        src = walked["sources"].get(mid) or {}
        video = any(t.startswith("V") for t in a["tracks"])
        media = src.get("media") or []
        managed = [m for m in media if m.get("kind") == "managed"]
        linked = [m for m in media if m.get("kind") == "linked"]
        mxf = [_video_mxf(_as_list(mxf_idx.get(mediaindex.umid_key(m.get("media_mob_id") or "")))) for m in managed]
        originals = source_files(src)
        row = {"clip": src.get("name") or mid, "tracks": a["tracks"], "uses": a["uses"],
               "first_tc": frames_to_tc(tc0 + a["first_rec"], nominal), "seconds": round(a["frames"] / max(seq_fps, 1), 1),
               "mxf_online": None, "linked": [nfc(m.get("path")) for m in linked], "original": originals[:1],
               "status": "ok", "flags": []}
        def flag(sev, rule, msg, fix=None):
            d = {"severity": sev, "rule": rule, "clip": row["clip"], "at": row["first_tc"], "tracks": a["tracks"], "message": msg}
            if fix:
                d["fix"] = fix
            findings.append(d)
            row["flags"].append(rule)
        if src.get("missing_mob"):
            flag("error", "missing_mob", "the cut points at a clip that is in no bin (Avid: DoComp missing mob)",
                 "find it with avid_find_missing_mob; restore the bin that held it")
            rows.append(row); continue
        # what the cut actually plays: the managed MXF if the clip has one, else the linked file
        play_mxf = None
        if managed:
            found = [p for p in mxf if p]
            # a consolidated clip carries its own MXF (first managed ref); deeper refs are the import's history
            row["mxf_online"] = bool(mxf and mxf[0])
            play_mxf = mxf[0] if mxf and mxf[0] else (found[0] if found else None)
            if not found:
                flag("error", "mxf_offline", "managed media not on any mounted volume (Media Offline)",
                     "mount the media drive, or re-import / relink the original below")
        for m in linked:
            p = nfc(m.get("path"))
            if paths.is_denied(p) or paths.on_network(p):
                flag("error", "linked_network", f"linked to a network share: {os.path.basename(p)}",
                     "copy to the local media drive and relink (an export crashed when the NAS dropped, 09-18)")
            elif not os.path.exists(p):
                flag("error", "linked_missing", f"linked file missing: {os.path.basename(p)}", "relink by file name")
        ph = [p for p in originals + [nfc(m.get('path')) for m in linked] if p in placeholders]
        if ph:
            flag("warn", "placeholder", f"plays a PLACEHOLDER frame grab ({os.path.basename(ph[0])}); never deliver",
                 "find the original (Avid MXF copy by name, or the source) and relink")
        if video:
            pv = probe(play_mxf) if play_mxf else None
            lv = probe(row["linked"][0]) if row["linked"] and not play_mxf else None
            info = pv or lv
            if info:
                row["video"] = info
                if info.get("width") and info.get("height") and (info["width"] < raster[0] and info["height"] < raster[1]):
                    orig = next((probe(o) for o in originals if os.path.splitext(o)[1].lower() in VIDEO_EXT + STILL_EXT
                                 and probe(o)), None) if play_mxf else None
                    dims = f"{info['width']}x{info['height']} {info.get('codec')}"
                    if orig and (orig.get("width") or 0) > info["width"]:
                        flag("warn", "low_res_proxy", f"plays a {dims} proxy; the original is {orig['width']}x{orig['height']}",
                             "relink/re-consolidate from the original before the online")
                    elif orig:
                        flag("info", "low_res_source", f"{dims}: the source itself is {orig['width']}x{orig['height']}",
                             "nothing to relink; upscale or accept")
                    else:
                        flag("warn", "low_res", f"{dims} in a {raster[0]}x{raster[1]} cut; original not on a local drive",
                             "find the full-res original before the online")
                if lv and (lv.get("codec") or "") not in EDIT_CODECS:
                    flag("warn", "foreign_codec", f"linked {lv.get('codec')} (long-GOP)", "transcode to DNx/ProRes before the online")
                if lv and lv.get("fps") and abs(lv["fps"] - seq_fps) > 0.01 and not os.path.splitext(row["linked"][0])[1].lower() in STILL_EXT:
                    flag("warn", "fps_mismatch", f"linked clip runs {lv['fps']} fps in a {seq_fps:g} fps cut",
                         "conform (the 10-02 uprez path) or check the motion adapter")
        gone = [p for p in originals if not paths.is_denied(p) and not paths.on_network(p) and not os.path.exists(p)]
        if originals and len(gone) == len(originals) and row["mxf_online"]:
            flag("info", "original_gone", f"original gone ({os.path.basename(originals[0])}); plays from its MXF",
                 "fine for this cut; cannot re-consolidate or uprez it")
        if any(f in row["flags"] for f in ("mxf_offline", "linked_missing", "linked_network", "missing_mob")):
            row["status"] = "offline"
            if local_idx is not None:
                cands = []
                for p in originals + row["linked"]:
                    cands += [c for c in local_idx.get(nfc(os.path.basename(p)).lower(), []) if c not in cands]
                row["relink_candidates"] = cands[:3]
        elif row["flags"]:
            row["status"] = "warn" if any(x["severity"] == "warn" and x["clip"] == row["clip"] for x in findings) else "info"
        rows.append(row)
    return rows, findings


SEV = {"error": 0, "warn": 1, "info": 2}
RULE_ORDER = ["missing_mob", "mxf_offline", "linked_missing", "linked_network", "placeholder", "low_res_proxy",
              "low_res", "foreign_codec", "fps_mismatch", "low_res_source", "original_gone"]


def _as_list(x):
    return x if isinstance(x, list) else ([x] if x else [])


def conform_check(project, sequence=None, rescan=True, write_file=True, relink_search=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    bin_path, item, _ = find_sequence(project, sequence)
    fps, nominal = fps_of(item.edit_rate)
    walked = walk(bin_path, item.mob_id)
    con = store.connect()
    idx_info = mediaindex.build(con) if rescan else None
    mxf_idx = mxf_lookup_all(con)
    vols = sorted({paths.volume_of(p) for s in walked["sources"].values() for p in source_files(s)} - {None, ""})
    local_idx = _local_index(vols) if relink_search else None
    rows, findings = check(walked, mxf_idx, _raster(name), fps, _placeholders(), nominal,
                           tc0=walked["tc_start"], local_idx=local_idx)
    findings.sort(key=lambda f: (SEV.get(f["severity"], 3), RULE_ORDER.index(f["rule"]) if f["rule"] in RULE_ORDER else 99, f["at"]))
    by_rule = {}
    for f in findings:
        by_rule.setdefault(f["rule"], 0)
        by_rule[f["rule"]] += 1
    offline = [r for r in rows if r["status"] == "offline"]
    verdict = "BLOCKED" if any(f["severity"] == "error" for f in findings) else \
        "OK WITH WARNINGS" if any(f["severity"] == "warn" for f in findings) else "CLEAN"
    tcs = lambda n: frames_to_tc(n, nominal)
    md = [f"# Conform check: {item.name}", "",
          f"{name} · {walked['length']} frames ({tcs(walked['length'])}) @ {fps:g} fps · {len(rows)} sources · "
          f"{len(walked['uses'])} segments · **{verdict}**", ""]
    if by_rule:
        md += ["| rule | count |", "|---|---|"] + [f"| {k} | {v} |" for k, v in sorted(by_rule.items(), key=lambda kv: -kv[1])] + [""]
    for sev, title in (("error", "Blocking"), ("warn", "Warnings"), ("info", "FYI")):
        fs = [f for f in findings if f["severity"] == sev]
        if fs:
            md += [f"## {title} ({len(fs)})"]
            md += [f"- `{f['at']}` {'/'.join(f['tracks'])} **{f['clip']}** — {f['message']}" for f in fs[:80]]
            if len(fs) > 80:
                md.append(f"- … {len(fs) - 80} more in the JSON")
            md.append("")
    if offline:
        md += ["## Relink list", "| clip | original | local candidate |", "|---|---|---|"]
        for r in offline:
            md.append(f"| {r['clip']} | {os.path.basename((r['original'] or r['linked'] or [''])[0])} | "
                      f"{(r.get('relink_candidates') or ['none found'])[0]} |")
        md.append("")
    md.append(f"_Binrunner conform_check · read-only · {round(time.time() - t0, 1)} s_")
    text = "\n".join(md)
    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        stem = f"{dt.datetime.now():%y%m%d-%H%M}_conform_{item.name[:60]}".replace("/", "_")
        path = os.path.join(d, stem + ".md")
        open(path, "w").write(text + "\n")
        json.dump({"rows": rows, "findings": findings}, open(os.path.join(d, stem + ".json"), "w"), indent=1, ensure_ascii=False)
    out = {"project": name, "sequence": item.name, "verdict": verdict, "sources": len(rows), "segments": len(walked["uses"]),
           "by_rule": by_rule, "findings": findings[:60], "findings_total": len(findings),
           "relink": [{k: r.get(k) for k in ("clip", "first_tc", "original", "linked", "relink_candidates")} for r in offline][:40],
           "report_file": path, "mxf_index": idx_info, "seconds": round(time.time() - t0, 1)}
    store.log_run(con, "conform_check", name, t0, verdict != "BLOCKED", f"{verdict}: {by_rule}", {"by_rule": by_rule})
    return out
