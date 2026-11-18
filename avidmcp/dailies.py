"""dailies_report: the Night AE's morning report (Phase 1 headline duty, R0 + a local report file).

Problems first, then what's ready. Built from the other R0 tools:
  live state (sense + open_bins) · what_changed since the last report · media_check
  · bin_lint · pair_check on the music bin.
Lamp DAILIES: dark = nothing needs the editor before cutting.
The report file goes to ~/.binrunner/reports/<project>/ (local disk; never the NAS, never a project folder).
"""
import json, os, time, datetime

from . import tools, store, project as proj
from .lint import lint_project
from . import paths

# info-level lint findings worth one line in the morning report (no action needed, but know it)
FYI_RULES = {"music_marks", "linked_media_missing", "duplicate_names"}

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))


def _last(con, project):
    r = con.execute("SELECT started, body FROM runs WHERE tool='dailies_report' AND project=? AND body IS NOT NULL "
                    "ORDER BY id DESC LIMIT 1", (project,)).fetchone()
    return (r[0], json.loads(r[1])) if r else (None, None)


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k), None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:200]}"


def dailies_report(project, music_bin="MUSIC", write_file=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    con = store.connect()
    prev_t, prev = _last(con, name)
    problems, watch, ready, notes, fyi = [], [], [], [], []

    # live session
    live, err = (None, "skipped") if os.environ.get("BINRUNNER_NO_LIVE") else _safe(tools.status)
    avid = (live or {}).get("avid", {})
    session = {"avid_running": avid.get("running"), "idle": avid.get("idle"), "open_project": avid.get("project_name")}
    if avid.get("api_answering") and avid.get("project_name") == name:
        ob, _ = _safe(tools.open_bins)
        if ob and ob.get("ok"):
            session["open_bins"] = ob["count"]
            if ob["unsaved"]:
                watch.append(f"{len(ob['unsaved'])} open bin(s) have unsaved changes in Avid: {', '.join(ob['unsaved'][:5])}")
            try:   # Avid's own Offline column vs the disk (drive remounted after the bins opened)
                from .mcapi import MCAPI
                from . import avidoffline
                ao = avidoffline.check(MCAPI(timeout=4.0), root, ob["bins"])
                if ao["stale"]:
                    watch.append(f"avid_offline_stale: {len(ao['stale'])} linked clip(s) show Offline in Avid but the "
                                 "files are on disk — reopen those bins or relaunch Avid (no relink needed): "
                                 + ", ".join(n for n, _ in ao["stale"][:6]))
                session["avid_offline_checked"] = ao["asked"]
            except Exception as e:
                notes.append(f"Avid offline-column check skipped: {type(e).__name__}")

    # what changed since the last report
    ch, err = _safe(tools.what_changed, name)
    added = []
    if ch:
        for b in ch["changed_bins"]:
            added += [(b["bin"], a["name"]) for a in b["added"] if a["kind"] == "clip"]
        if ch["bins_gone"]:
            problems.append(f"{len(ch['bins_gone'])} bin(s) disappeared since the last check: {', '.join(ch['bins_gone'][:5])}")
        for m in ch.get("bins_moved", []):
            notes.append(f"bin moved/renamed: {m['from']} → {m['to']} ({int(m['shared'] * 100)}% same clips)")
        if ch.get("empty_bins_gone"):
            notes.append(f"{len(ch['empty_bins_gone'])} empty bin(s) removed: {', '.join(ch['empty_bins_gone'][:5])}")
        if ch.get("bins_saving"):
            notes.append(f"{len(ch['bins_saving'])} bin(s) were mid-save (fresh .wrt, no .avb yet) and were skipped, "
                         f"not reported lost: {', '.join(ch['bins_saving'][:5])}")
        if ch["new_baselines"]:
            notes.append(f"first look at {ch['new_baselines']} bin(s): baseline recorded, changes show from the next report")
    else:
        notes.append(f"what_changed failed: {err}")

    # media
    mc, err = _safe(tools.media_check, name, None, True, False, 100000)
    if mc:
        tot = mc["totals"]
        off_names = {(o["bin"], o["name"]) for o in mc["offline"]}
        new_off = [f"{n} [{b.split('/')[-1]}]" for b, n in added if (b, n) in off_names]
        if new_off:
            problems.append(f"{len(new_off)} NEW clip(s) are offline: {', '.join(new_off[:8])}")
        cur_ids = set(mc.get("offline_ids") or [])
        if prev and prev.get("offline_ids") is not None:
            before = set(prev["offline_ids"])
            went = cur_ids - before
            names = {o["mob_id"]: f"{o['name']} [{o['bin'].split('/')[-1]}]" for o in mc["offline"]}
            already = {n for n in new_off}
            went_named = [names.get(i, i[-12:]) for i in sorted(went)]
            went_named = [n for n in went_named if n not in already]
            if went_named:
                problems.append(f"{len(went_named)} existing clip(s) went OFFLINE since the last report: "
                                + ", ".join(went_named[:8]) + (" …" if len(went_named) > 8 else ""))
            back = len(before - cur_ids)
            if back:
                ready.append(f"{back} clip(s) came back online (or were removed) since the last report")
        elif prev and prev.get("media"):
            d = tot["offline"] - prev["media"]["offline"]
            if d > 0:
                problems.append(f"offline clips went UP by {d} since the last report ({prev['media']['offline']} → {tot['offline']})")
        if not paths.assume_present_roots():   # live only: a replay cannot know what was mounted that day
            for v in mc.get("volumes") or []:
                if not v["mounted"] and v["refs"] >= 3:
                    problems.append(f"media_volume_unmounted: '{v['volume']}' is not mounted but {v['refs']} clip media "
                                    "ref(s) live on it (drive attached but not mounted? `diskutil mount`; then reopen "
                                    "the bins / relaunch Avid)")
        ready.append(f"media: {tot['online']} online, {tot['offline']} offline, {tot['unknown']} with no media refs "
                     f"(of {tot['clips']} clips)")
    else:
        problems.append(f"media_check failed: {err}")

    # lint
    fyi_by = {}
    li, err = _safe(lint_project, name)
    if li and "counts" in li:
        for f in li["findings"]:
            line = f"{f['rule']} · {f['bin'].split('/')[-1]}: {f['message']}" + (f" ({f['item'][:120]})" if f.get("item") else "")
            if f["severity"] == "error":
                problems.append(line)
            elif f["severity"] == "warn":
                watch.append(line)
            elif f["rule"] in FYI_RULES:
                fyi_by.setdefault(f["rule"], []).append(f)
        ready.append(f"bin lint: {li['counts']['error']} errors, {li['counts']['warn']} warnings, {li['counts']['info']} info")
        for rule, fs in sorted(fyi_by.items()):   # one FYI line per rule, however many bins
            per = [f"{x['bin'].split('/')[-1]}: {x['message'].split(' ')[0]}" for x in fs]
            fyi.append(f"{rule} · {len(fs)} bin(s) — " + "; ".join(per[:8]) + (" …" if len(per) > 8 else "")
                       + (f" ({fs[0]['item'][:90]})" if len(fs) == 1 and fs[0].get("item") else ""))
    else:
        notes.append(f"bin_lint skipped: {(li or {}).get('error') or err}")

    # music pairs
    pc, err = _safe(tools.pair_check, name, music_bin)
    if pc:
        rev = [r for r in pc["results"] if r["verdict"] != "READY"]
        for r in rev:
            watch.append(f"music pair {r['verdict']}: {r['original']} + {r['instrumental']} — {'; '.join(r.get('reasons', []))}")
        if pc["need_offset"]:
            watch.append(f"{len(pc['need_offset'])} music pair(s) are offset from each other (a timecode group would be out of sync): "
                         + ", ".join(f"{x['original']} {x['offset_s']:+.2f}s" for x in pc["need_offset"][:6]))
        ready.append(f"music pairs: {pc['ready']}/{pc['pairs']} READY, {len(pc['in_sync_by_timecode'])} line up by timecode")
    else:
        notes.append(f"pair_check skipped ({music_bin}): {err}")

    # transcripts
    from .transcripts import transcript_tracker
    tt, err = _safe(transcript_tracker, name)
    if tt:
        c = tt["counts"]
        if tt["late"]:
            watch.append(f"{len(tt['late'])} interview(s) past the {tt['sla_hours']:g} h transcript SLA with no transcript on local disk: "
                         + ", ".join(tt["late"][:8]) + (" …" if len(tt["late"]) > 8 else ""))
        ready.append(f"transcripts: {c['transcribed']}/{c['interviews']} interviews transcribed, {c['missing']} pending, {c['late']} late")
    else:
        notes.append(f"transcript_tracker skipped: {err}")

    if added:
        ready.append(f"{len(added)} new clip(s) since the last report")
    # new vs standing: a problem already reported last time is carried compactly (alarm fatigue kills nightly reports)
    def _key(line):
        return line.split(":")[0].strip()
    first_seen = dict((prev or {}).get("problem_first_seen") or {})
    now_ts = paths.now()
    seen = {}
    for p in problems:
        k = _key(p)
        seen[k] = first_seen.get(k, now_ts)
    new_p = [p for p in problems if seen[_key(p)] == now_ts]
    standing = [p for p in problems if seen[_key(p)] != now_ts]
    lamp = "LIT" if problems else "DARK"
    now = datetime.datetime.fromtimestamp(paths.now())
    md = [f"# Dailies — {name} — {now:%a %b %d %Y, %H:%M}",
          f"DAILIES lamp: **{lamp}**" + (f" · since {datetime.datetime.fromtimestamp(prev_t):%b %d %H:%M}" if prev_t else " · first report"),
          "", "## Needs you" if problems else "## Needs you\nNothing. Dailies are up."]
    md += [f"- **NEW** {p}" for p in new_p]
    md += [f"- (open since {datetime.datetime.fromtimestamp(seen[_key(p)]):%b %d}) {p}" for p in standing]
    if watch:
        md += ["", "## Worth a look"] + [f"- {w}" for w in watch]
    md += ["", "## Ready"] + [f"- {r}" for r in ready]
    if fyi:
        md += ["", "## FYI"] + [f"- {n}" for n in fyi]
    if notes:
        md += ["", "## Notes"] + [f"- {n}" for n in notes]
    md += ["", f"_Binrunner · read-only · {round(time.time() - t0, 1)} s_"]
    text = "\n".join(md)

    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{now:%y%m%d-%H%M}_dailies.md")
        open(path, "w").write(text + "\n")

    out = {"project": name, "lamp": lamp, "problems": problems, "new_problems": new_p, "standing_problems": standing,
           "problem_first_seen": seen, "watch": watch, "ready": ready, "notes": notes, "fyi": fyi,
           "session": session, "report_file": path, "markdown": text, "seconds": round(time.time() - t0, 1),
           "media": (mc or {}).get("totals")}
    store.log_run(con, "dailies_report", name, t0, lamp == "DARK", f"lamp {lamp}: {len(problems)} problems, {len(watch)} to watch",
                  {**{k: out[k] for k in ("lamp", "problems", "watch", "ready", "media", "problem_first_seen")},
                   "offline_ids": (mc or {}).get("offline_ids")})
    return out
