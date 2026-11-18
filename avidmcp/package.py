"""turnover_package (Phase 3): everything sound/post needs for one cut version, in ONE local folder.

  <Binrunner Outputs>/<project>/<YYMMDD>/<SEQUENCE>_TURNOVER_PKG/
    MANIFEST.md                      what is in here, verdicts, checksums, who it is for
    turnover_sound.md                track lanes / wrong-lane clips / mutes (turnover_sound)
    cue_sheet.csv + cue_sheet.md     music cues (cue_sheet)
    conform.md                       offline / placeholders / low-res / relink list (conform_check)
    <SEQ>_TURNOVER_<day>.aaf         sound AAF (output profile=turnover), verified          [apply]
    <SEQ>_REVIEW_<day>.mov + _TCW    reference picture + timecode-burned review copy        [apply, with_reference]
apply=False writes the three reports only (no Avid). apply=True also drives Avid's exports (any open project
may export; Avid must be Idle; one writer at a time). Never overwrites: a taken folder name gets _v2.
"""
import datetime as dt, hashlib, os, shutil, time

from . import project as proj, store
from .output import OUT_ROOT, check_out_dir, output, find_sequence


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def turnover_package(project, sequence=None, apply_=False, with_reference=True, to=None):
    from .turnover import turnover_sound
    from .cuesheet import cue_sheet
    from .conform import conform_check
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    _, item, _ = find_sequence(project, sequence)
    # the editor 11-12: online cleanup runs before AAF/master turnovers. Default = the newest ONLINE copy of the live cut.
    from .online import latest_online
    online = item.name if "_ONLINE_" in item.name else None
    if sequence is None and not online:
        cleaned = latest_online(root, item.name)
        if cleaned:
            _, item, _ = find_sequence(project, cleaned)
            online = cleaned
    day = dt.date.today().strftime("%y%m%d")
    base = os.path.join(OUT_ROOT, name, day)
    stem = item.name.replace("/", "_") + "_TURNOVER_PKG"
    folder, v = os.path.join(base, stem), 1
    while os.path.exists(folder):
        v += 1
        folder = os.path.join(base, f"{stem}_v{v}")
    folder = check_out_dir(folder)
    os.makedirs(folder)
    seq = item.name
    snd = turnover_sound(project, seq)
    cs = cue_sheet(project, seq)
    cf = conform_check(project, seq, rescan=False)
    files = {}
    for src, dst in ((snd.get("report_file"), "turnover_sound.md"), ((cs.get("files") or {}).get("csv"), "cue_sheet.csv"),
                     ((cs.get("files") or {}).get("md"), "cue_sheet.md"),
                     ((cs.get("files") or {}).get("recordings_csv"), "cue_sheet_recordings.csv"), (cf.get("report_file"), "conform.md")):
        if src and os.path.exists(src):
            shutil.copy2(src, os.path.join(folder, dst))
            files[dst] = os.path.join(folder, dst)
    exports = {}
    if apply_:
        exports["aaf"] = output(project, seq, profile="turnover", apply_=True, out_dir=folder, to=to)
        if with_reference:
            for attempt in (1, 2):      # 11-13: Avid can drop the ExportFile that follows an AAF export -> retry once
                exports["reference"] = output(project, seq, profile="preview", apply_=True, out_dir=folder, to=to,
                                              allow_missing=True)
                if exports["reference"].get("ok") or exports["reference"].get("export_file"):
                    break
                time.sleep(10)
    aaf_ok = (exports.get("aaf") or {}).get("ok")
    a = exports.get("aaf") or {}
    if a.get("export_file") and os.path.exists(a["export_file"]):
        # rebuild the cue sheet now the AAF exists: its header names the export, when, and who (the editor 11-12)
        cs = cue_sheet(project, seq, export={
            "at": dt.datetime.fromtimestamp(os.path.getmtime(a["export_file"])).astimezone(),
            "file": a["export_file"], "composition": (a.get("probe") or {}).get("composition", "")})
        for src, dst in (((cs.get("files") or {}).get("csv"), "cue_sheet.csv"), ((cs.get("files") or {}).get("md"), "cue_sheet.md"),
                         ((cs.get("files") or {}).get("recordings_csv"), "cue_sheet_recordings.csv")):
            if src and os.path.exists(src):
                shutil.copy2(src, os.path.join(folder, dst))
    ready = bool(snd.get("ready")) and cf.get("verdict") != "BLOCKED" and (aaf_ok if apply_ else True) and bool(online)
    lines = [f"# Turnover package: {seq}", "", f"{name} · built {dt.datetime.now():%Y-%m-%d %H:%M} by Binrunner"
             + (f" · for {', '.join(to)}" if to else ""), "",
             f"**{'READY' if ready else 'NOT READY'}**" + ("" if apply_ else " (reports only: run with apply=true for the AAF + reference)"), "",
             "| part | verdict | file |", "|---|---|---|",
             f"| sound check | {'ready' if snd.get('ready') else str(len([f for f in snd['findings'] if f['severity'] == 'warn'])) + ' to fix'} | turnover_sound.md |",
             f"| cue sheet | {len(cs['cues'])} cues, music {cs['music_duration']} | cue_sheet.csv / .md |",
             f"| conform | {cf['verdict']} {cf['by_rule']} | conform.md |",
             f"| online cleanup | {'done: ' + online if online else 'NOT RUN: run online_cleanup (duplicate, quit Avid, edit, verify) first'} | — |"]
    for k, r in exports.items():
        f = r.get("export_file")
        lines.append(f"| {k} | {'verified' if r.get('ok') else 'FAILED: ' + str(r.get('summary') or r.get('refused'))} | "
                     f"{os.path.basename(f) if f else '—'} |")
        if r.get("review_file"):
            lines.append(f"| {k} review copy | TC burn {r.get('tc_burned')} | {os.path.basename(r['review_file'])} |")
    sums = []
    for fn in sorted(os.listdir(folder)):
        p = os.path.join(folder, fn)
        if os.path.isfile(p) and fn != "MANIFEST.md":
            sums.append(f"{_sha(p)}  {fn}")
    lines += ["", "## Checksums (sha256)", "```", *sums, "```", "",
              f"_Binrunner turnover_package · {round(time.time() - t0, 1)} s_"]
    open(os.path.join(folder, "MANIFEST.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    out = {"project": name, "sequence": seq, "online_cleanup": online or "not run", "folder": folder, "ready": ready, "files": sorted(os.listdir(folder)),
           "exports": {k: {x: r.get(x) for x in ("ok", "summary", "refused", "export_file", "review_file", "probe")} for k, r in exports.items()},
           "seconds": round(time.time() - t0, 1)}
    store.log_run(store.connect(), "turnover_package", name, t0, ready, f"{'READY' if ready else 'NOT READY'} {folder}", {})
    return out
