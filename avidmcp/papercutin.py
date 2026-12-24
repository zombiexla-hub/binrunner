"""paper_cut_in (Phase 4, Associate Editor): a paper cut becomes a string-out sequence in a new bin.

The paper cut gives, per bite, the interview and the QUOTE; timecodes are optional hints. Cut points are placed
from the words (quotecut), the bin is written offline (papercut.build, spike P1), markers go on through the API.

  stage="plan"     listen to the source audio, place every in and out, write plan + report + markers to
                   ~/.binrunner/reports/<project>/papercut_<stamp>/. Writes nothing to any project.
  stage="build"    apply=true: write the string-out as a NEW bin `_BINRUNNER/BR PAPERCUT <YYMMDD>[.n]` in a
                   duplicate project. Avid must be closed (a bin file is placed in the project folder).
  stage="markers"  apply=true: with that project open in Avid and idle, put one Blue "cut in here" marker per
                   bite on its first quoted word, then close the bin so Avid saves it.

Settings: whisper_cli, whisper_model (a ggml model; Marker Studio's is used when it is installed),
whisper_dtw, stringout_template_bin + stringout_template (an Avid-made sequence with V1, A1, A2 to copy the
format from; default: a sequence of that name in the interviews bin).
"""
from __future__ import annotations
import datetime as dt, glob, hashlib, json, os, re, shutil, tempfile, time

from . import avb_container as ac, binread, config, guard, mediaindex, papercut, paths, project as proj, quotecut as qc
from . import sense, store, writer
from .transcripts import _config, base_name

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
CACHE_DIR = os.path.expanduser("~/.binrunner/cache/quotecut")
BR_FOLDER = "_BINRUNNER"
MS_MODEL = "/Library/Application Support/Marker Studio/engine/models/ggml-large-v3-turbo.bin"
NOT_SOURCE = re.compile(r"(^|/)(BR |AAF EXPORTS|_BINRUNNER|_DUPLICATES|CUT SOURCES)", re.I)


def _listener(project_name):
    model = os.path.expanduser(config.setting("whisper_model", "") or "") or (MS_MODEL if os.path.isfile(MS_MODEL) else "")
    if not model or not os.path.isfile(model):
        raise RuntimeError("paper_cut_in needs whisper.cpp: set whisper_model (path to a ggml model) in ~/.binrunner/config.yaml")
    cli = config.setting("whisper_cli", "whisper-cli")
    if not shutil.which(cli) and not os.path.isfile(cli):
        raise RuntimeError(f"whisper.cpp CLI not found: {cli!r} (setting whisper_cli)")
    lang = config.setting("whisper_language", "en")
    return qc.Listener(cli, model, config.setting("whisper_dtw"), "en" if lang == "auto" else lang,
                       os.path.join(CACHE_DIR, project_name))


def _rate(er):
    try:
        if "/" in str(er):
            a, b = str(er).split("/")
            return float(a) / float(b)
        return float(er)
    except (TypeError, ValueError):
        return None


def find_source_bin(project, interviews, name=None):
    """(path, snapshot dict) of the bin that holds a master clip for every interview in the plan."""
    pname = guard.project_name(proj.find_project(project))
    sfx = _config(pname)["generation_suffixes"]

    def covers(path):
        snap = binread.read_bin(path, with_media=True).to_dict()
        have = {base_name(i["name"], sfx) for i in snap["items"] if i["kind"] == "clip"}
        return snap, sorted(set(interviews) - have)
    if name:
        p = proj.resolve_bin(project, name)
        snap, missing = covers(p)
        if missing:
            raise LookupError(f"bin {name!r} has no master clip for: {missing}")
        return p, snap
    hits = []
    for b in proj.list_bins(project):
        if b["trash"] or NOT_SOURCE.search(b["bin"]) or "interview" not in os.path.basename(b["bin"]).lower():
            continue
        snap, missing = covers(b["path"])
        if not missing:
            hits.append((b, snap))
    if len(hits) != 1:
        raise LookupError("name the bin that holds the interview masters (source_bin=...): "
                          + (f"several fit: {[h[0]['bin'] for h in hits]}" if hits else "no bin with 'interview' in its name holds them all"))
    return hits[0][0]["path"], hits[0][1]


def media_map(snap, interviews, sfx):
    """{interview: {"media": best local file, "dur": seconds}} from a bin snapshot read with_media."""
    from . import transcribe
    by = {}
    for it in snap["items"]:
        if it["kind"] == "clip":
            by.setdefault(base_name(it["name"], sfx), []).append(it)
    lk = mediaindex.lookup()
    out = {}
    for n in interviews:
        m = transcribe.best_media(by.get(n, []), lk)
        out[n] = {"media": m, "dur": transcribe._duration(m) if m else None}
    return out


KINDS = {"papercut": ("paper_cut_in", "BR PAPERCUT"), "stringout": ("stringout", "BR STRINGOUT")}


def _latest_run(pname, kind="papercut"):
    runs = sorted(glob.glob(os.path.join(glob.escape(os.path.join(REPORT_DIR, pname)), kind + "_*", "plan.json")))
    if not runs:
        raise FileNotFoundError(f"no {KINDS[kind][0]} plan for this project yet: run stage='plan' first")
    return os.path.dirname(runs[-1])


def _source_sig(snap, interviews, sfx):
    """What the plan depends on in the interview bin: the masters, their lengths and their media. Avid re-saves bins all
    the time, so the file itself is no measure."""
    rows = sorted([i["mob_id"], i["name"], i.get("length"), sorted(m.get("path") or "" for m in i.get("media") or [])]
                  for i in snap["items"] if i["kind"] == "clip" and base_name(i["name"], sfx) in interviews)
    return hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def plan(project, plan_file=None, tsv=None, source=None, max_lead=qc.MAX_LEAD, fps=None, log=None, rows=None,
         kind="papercut", extra=None):
    """Place every bite and write the run folder. Rows come from `plan_file` (a paper cut) or are given
    directly (`rows`, times in seconds: the string-out tool passes transcript search hits)."""
    t0 = time.time()
    tool = KINDS[kind][0]
    root = proj.find_project(project)
    pname = guard.project_name(root)
    given = rows
    if given is None:
        plan_file = paths.check_read(os.path.expanduser(plan_file))
        rows = qc.load_plan(plan_file, fps or 25.0, paths.check_read(os.path.expanduser(tsv)) if tsv else None)
    interviews = sorted({r["interview"] for r in rows})
    src, snap = find_source_bin(project, interviews, source)
    sfx = _config(pname)["generation_suffixes"]
    rates = {_rate(i.get("edit_rate")) for i in snap["items"] if i["kind"] == "clip" and base_name(i["name"], sfx) in interviews} - {None}
    if fps is None:
        if not rates or not papercut.same_rate(min(rates), max(rates)):
            raise ValueError(f"interview masters do not share one frame rate ({sorted(rates)}): pass fps")
        fps = max(rates)
        if given is None:
            rows = qc.load_plan(plan_file, fps, paths.check_read(os.path.expanduser(tsv)) if tsv else None)
    mm = media_map(snap, interviews, sfx)
    from .pull import load_transcripts
    res = qc.cut_points(rows, mm, load_transcripts(pname), fps, _listener(pname), max_lead=max_lead, log=log)
    out = os.path.join(REPORT_DIR, pname, kind + "_" + dt.datetime.now().strftime("%y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    for k in ("plan", "report", "markers"):
        json.dump(res[k], open(os.path.join(out, k + ".json"), "w"), indent=1)
    meta = {"when": dt.datetime.now().isoformat(timespec="seconds"), "project": pname, "kind": kind, "plan_file": plan_file,
            "plan_sha256": _sha(plan_file) if plan_file else None, "fps": fps, "source_bin": os.path.relpath(src, root),
            "source_sig": _source_sig(snap, interviews, sfx), "max_lead_s": max_lead, "summary": res["summary"], "problems": res["problems"], **(extra or {})}
    json.dump(meta, open(os.path.join(out, "run.json"), "w"), indent=1)
    s = res["summary"]
    store.log_run(store.connect(), tool, pname, t0, not res["problems"],
                  f"plan: {s['placed']}/{s['bites']} bites placed, {len(s['flagged'])} flagged", {"run": out})
    tc = lambda f: "%02d:%02d:%02d:%02d" % (f // fps // 3600, f // fps // 60 % 60, f // fps % 60, f % fps)
    return {"ok": not res["problems"], "stage": "plan", "run": out, "fps": fps, "length": tc(s["frames"]),
            "summary": {k: v for k, v in s.items() if k != "flagged"}, "problems": res["problems"],
            "flagged": s["flagged"][:60], "media_missing": sorted(k for k, v in mm.items() if not v["media"]),
            "next": "review the flagged bites, then stage='build' with apply=true (Avid closed)"}


def build(project, name="PAPERCUT", run=None, source=None, apply=False, kind="papercut"):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = os.path.join(REPORT_DIR, pname, os.path.expanduser(run)) if run else _latest_run(pname, kind)
    meta = json.load(open(os.path.join(run, "run.json")))
    kind = meta.get("kind", kind)
    tool, prefix = KINDS[kind]
    rows = json.load(open(os.path.join(run, "plan.json")))
    if meta.get("problems"):
        return {"ok": False, "stage": "build", "refused": "the plan has bites that could not be placed", "problems": meta["problems"]}
    day = dt.datetime.now().strftime("%y%m%d")
    n = 1
    while os.path.exists(os.path.join(root, BR_FOLDER, f"{prefix} {day}{'' if n == 1 else '.' + str(n)}.avb")):
        n += 1
    tag = day + ("" if n == 1 else "." + str(n))
    bin_name, seq = f"{prefix} {tag}.avb", f"{name}_{tag}_BR"
    dest = os.path.join(root, BR_FOLDER, bin_name)
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "sequence": seq, "bites": len(rows),
            "frames": sum(r["len"] for r in rows)}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    if not guard.may_write(root):
        raise guard.WriteRefused(guard.why_not(root))
    if sense.avid_running():
        raise guard.WriteRefused("Avid is running: quit Avid first (the string-out is placed as a new bin file)")
    why = ac.refuse_target(root, dest)
    if why:
        raise guard.WriteRefused(why)
    src = proj.resolve_bin(project, source) if source else os.path.join(root, meta["source_bin"])
    if meta.get("source_sig"):
        now = _source_sig(binread.read_bin(src, with_media=True).to_dict(), sorted({r["interview"] for r in rows}),
                          _config(pname)["generation_suffixes"])
        if now != meta["source_sig"]:
            return {"ok": False, "stage": "build", "refused": "the interview clips changed since this plan was made: run stage='plan' again"}
    tbin = os.path.expanduser(config.setting("stringout_template_bin", "") or "") or None
    tname = config.setting("stringout_template", "STRINGOUT_TEMPLATE")
    work = tempfile.mkdtemp(prefix="papercut-", dir=os.path.expanduser("~/.binrunner"))
    try:
        private = os.path.join(work, "source.avb")
        shutil.copy2(src, private)                                   # the project's bin is never opened for parsing
        tmp_out = os.path.join(work, bin_name)
        rec = papercut.build(private, rows, tmp_out, seq, template=tname, template_bin=tbin)
        if not rec.get("ok"):
            return {"ok": False, "stage": "build", "refused": "build or verify failed", "detail": {k: v for k, v in rec.items() if k not in ("masters", "via")}}
        uid = ac.bin_uid(tmp_out)
        clash = [os.path.relpath(os.path.join(dp, fn), root) for dp, _d, fs in os.walk(root) for fn in fs
                 if fn.endswith(".avb") and not fn.startswith("._") and os.path.relpath(dp, root).split(os.sep)[0] != "Trash" and ac.bin_uid(os.path.join(dp, fn)) == uid]
        if clash:
            return {"ok": False, "stage": "build", "refused": f"bin UID clash with {clash}"}
        h = _sha(tmp_out)
        with writer.job(tool, pname):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if sense.avid_running():                                 # the build took a while: look again right before
                raise guard.WriteRefused("Avid was started during the build: quit it and run stage='build' again")
            try:
                ac.put_file(tmp_out, dest)
            except FileExistsError:
                raise guard.WriteRefused(f"{os.path.relpath(dest, root)} appeared during the build; nothing was replaced")
            ok = _sha(dest) == h and bool(ac.check(dest).get("ok")) and not ac.refuse_target(root, dest)
            if not ok:                                               # it is ours and a moment old: take it out again
                bad = os.path.join(run, "failed_" + bin_name)
                shutil.move(dest, bad)
                return {**todo, "ok": False, "applied": False, "refused": f"the bin did not pass its checks in place; it was moved to {bad}"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    markers = json.load(open(os.path.join(run, "markers.json")))
    receipt = {"when": dt.datetime.now().isoformat(timespec="seconds"), "dest": dest, "bin": os.path.relpath(dest, root), "sequence": seq,
               "mob_id": rec["mob_id"], "frames": rec["frames"], "bites": rec["bites"], "sha256": h, "verify": rec["verify"],
               "markers_planned": len(markers), "markers_placed": 0}
    json.dump(receipt, open(os.path.join(run, "receipt.json"), "w"), indent=1, default=str)
    store.log_run(store.connect(), tool, pname, t0, ok, f"build: {seq} ({rec['bites']} bites, {rec['frames']} frames)", {"run": run})
    return {**todo, "ok": ok, "applied": True, "sha256": h, "verify": rec["verify"], "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid, then stage='markers' with apply=true puts {len(markers)} cut-in markers on the sequence"}


def markers(project, run=None, apply=False, keep_open=False, kind="papercut"):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = os.path.join(REPORT_DIR, pname, os.path.expanduser(run)) if run else _latest_run(pname, kind)
    tool = KINDS[json.load(open(os.path.join(run, "run.json"))).get("kind", kind)][0]
    rp = os.path.join(run, "receipt.json")
    if not os.path.exists(rp):
        return {"ok": False, "stage": "markers", "refused": "this plan has not been built yet: run stage='build' first"}
    rec, marks = json.load(open(rp)), json.load(open(os.path.join(run, "markers.json")))
    if not apply:
        return {"ok": True, "stage": "markers", "applied": False, "bin": rec["bin"], "sequence": rec["sequence"], "markers": len(marks),
                "next": f"apply=true with {pname} open in Avid and idle"}
    from .mcapi import MCAPI
    from .mobid import api_id
    from .livebins import LiveBinError, Session
    dest, mob = rec["dest"], api_id(rec["mob_id"])
    if not os.path.exists(dest):
        return {"ok": False, "stage": "markers", "refused": f"{rec['bin']} is no longer there"}
    out = {"stage": "markers", "applied": True, "bin": rec["bin"], "sequence": rec["sequence"], "planned": len(marks)}
    want = {(m["frame"], m["comment"]) for m in marks}
    info = lambda m: {"name": "Binrunner", "user": "Binrunner", "track_label": {"type": "TRACKTYPE_PICTURE", "number": 1},
                      "offset": m["frame"], "length": 1, "comment": m["comment"], "color": m["color"]}
    try:
        with writer.job(tool, pname):
            c = MCAPI(timeout=20.0)
            got = lambda: {(int(x.get("offset", -1)), x.get("comment")) for body in c.stream("GetMarkers", {"mob_id": mob})
                           for x in (body.get("info") or body.get("markers") or [])}
            with Session(c, root, tool, [dest], steady=True) as s:
                out["backup"] = s.backup
                s.open(dest)
                have = got()
                todo = [m for m in marks if (m["frame"], m["comment"]) not in have]
                failed = []
                for k in range(0, len(todo), 20):
                    try:
                        s.change("AddMarkers", {"mob_id": mob, "info": [info(m) for m in todo[k:k + 20]]}, f"{k}+20")
                    except guard.WriteRefused:
                        raise
                    except Exception:                         # one bad marker must not lose the batch: add the rest singly
                        there = got()
                        for m in [m for m in todo[k:k + 20] if (m["frame"], m["comment"]) not in there]:
                            try:
                                s.change("AddMarkers", {"mob_id": mob, "info": [info(m)]}, m["comment"][:40])
                            except guard.WriteRefused:
                                raise
                            except Exception as e:
                                failed.append({"comment": m["comment"][:40], "error": f"{type(e).__name__}: {str(e)[:80]}"})
                if failed:
                    out["failed"] = failed[:20]
                out.update(added=len(todo) - len(failed), missing=len(want - got()))
                out["closed"] = s.save(dest, wait=bool(todo)) or not todo
                if keep_open:
                    s.show(dest)
            out["notes"] = s.notes
    except (guard.WriteRefused, LiveBinError, writer.WriterBusy) as e:
        return {**out, "ok": False, "applied": "added" in out, "refused": str(e)}
    out["ok"] = out["missing"] == 0 and out["closed"]
    rec["markers_placed"] = len(marks) - out["missing"]
    json.dump(rec, open(rp, "w"), indent=1, default=str)
    store.log_run(store.connect(), tool, pname, t0, out["ok"], f"markers: {rec['markers_placed']}/{len(marks)} on {rec['sequence']}", {"run": run})
    return out


def paper_cut_in(project, plan_file=None, stage="plan", apply=False, name="PAPERCUT", run=None, source_bin=None, tsv=None,
                 max_lead=qc.MAX_LEAD):
    if stage == "plan":
        if not plan_file:
            return {"ok": False, "refused": "stage='plan' needs plan_file (a paper cut .json, or a paper cut data .py)"}
        return plan(project, plan_file, tsv=tsv, source=source_bin, max_lead=max_lead)
    if stage == "build":
        return build(project, name=name, run=run, source=source_bin, apply=apply)
    if stage == "markers":
        return markers(project, run=run, apply=apply)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build, markers)"}


def stringout(project, query, who=None, stage="plan", apply=False, name=None, max_bites=40, run=None):
    """Topic string-out: every bite where the cast talks about `query` (transcript search, the same one `pull`
    uses), cut clean from the words like a paper cut, as ONE sequence in a new bin `_BINRUNNER/BR STRINGOUT <date>`.
    Stages as in paper_cut_in: plan (search + listen, writes nothing to a project), build, markers."""
    if stage == "plan":
        from .pull import search
        res = search(project, query, who, context_s=0.0, max_bites=max_bites)
        rows = [{"interview": b["interview"], "quote": b["text"], "quote_end": b["text"], "in_s": b["t_start"], "out_s": b["t_end"],
                 "speaker": (who or b["interview"].split("_")[0])} for b in res["bites"]]
        if not rows:
            return {"ok": False, "stage": "plan", "refused": f"no bites found for {query!r}", "interviews_searched": res["interviews_searched"]}
        out = plan(project, rows=rows, kind="stringout", extra={"query": query, "who": who, "found": res["total"], "ranked": res["ranked"]})
        out.update(query=query, who=who, found=res["total"], bites=[{"interview": r["interview"], "starts": " ".join(r["quote"].split()[:10])} for r in rows][:60])
        return out
    if stage == "build":
        if name is None:
            meta = json.load(open(os.path.join(os.path.expanduser(run) if run else _latest_run(guard.project_name(proj.find_project(project)), "stringout"), "run.json")))
            name = "STRINGOUT-" + re.sub(r"[^A-Za-z0-9]+", "-", (meta.get("query") or "topic")).strip("-").upper()[:40]
        return build(project, name=name, run=run, apply=apply, kind="stringout")
    if stage == "markers":
        return markers(project, run=run, apply=apply, kind="stringout")
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, build, markers)"}
