"""handoff_notes: the end-of-shift report (Phase 1 duty, R1: writes a local markdown file only).

Reads Binrunner's own run receipts (store.runs) since the last handoff (or the last `hours`) and
tells the editor, before they sit down: what got done, what broke, what is waiting on them.
Nothing here touches Avid or a project folder. Report copy: ~/.binrunner/reports/<project>/.
"""
import datetime as dt
import json, os, time

from . import project as proj, store

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
LAMPS = {"dailies_report": "DAILIES", "group_pair": "GROUPS", "transcript_tracker": "TRANSCRIPTS"}


def _since(con, project, hours):
    r = con.execute("SELECT started FROM runs WHERE tool='handoff_notes' AND project=? ORDER BY id DESC LIMIT 1",
                    (project,)).fetchone()
    last = r[0] if r else None
    floor = time.time() - hours * 3600
    return max(last, floor) if last else floor, last


def _fmt_t(t):
    return dt.datetime.fromtimestamp(t).strftime("%H:%M")


def handoff_notes(project, hours=12.0, write_file=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    con = store.connect()
    since, last = _since(con, name, hours)
    rows = con.execute("SELECT tool, started, finished, ok, summary, body FROM runs WHERE project=? AND started>=? "
                       "AND tool!='handoff_notes' ORDER BY id", (name, since)).fetchall()
    done, broken, waiting, lamps = [], [], [], {}
    for tool, started, finished, ok, summary, body in rows:
        b = json.loads(body) if body else {}
        when = _fmt_t(started)
        if tool == "group_pair":
            made, failed, skipped = b.get("made", []), b.get("failed", []), b.get("skipped", [])
            if made:
                done.append(f"{when} group_pair: {len(made)} group(s) made + verified in {b.get('dest_bin')}: "
                            + ", ".join(m.get("group", "")[:40] for m in made[:6]) + (" …" if len(made) > 6 else ""))
            for f in failed:
                broken.append(f"{when} group_pair: {f.get('original')} + {f.get('instrumental')}: {f.get('error', f.get('status'))}")
            for s in skipped:
                if "REVIEW" in s.get("why", ""):
                    waiting.append(f"music pair needs your ear: {s['original']} + {s['instrumental']} — {s['why']}")
            lamps["GROUPS"] = b.get("lamp", "LIT" if failed else "DARK")
        elif tool == "dailies_report":
            lamps["DAILIES"] = b.get("lamp", "?")
            for p in b.get("problems", []):
                waiting.append(f"dailies: {p}")
            done.append(f"{when} dailies report ({b.get('lamp')}): {summary}")
        elif tool == "transcript_tracker":
            lamps["TRANSCRIPTS"] = b.get("lamp", "?")
            if b.get("late"):
                waiting.append(f"transcripts late: {', '.join(b['late'][:8])}" + (" …" if len(b["late"]) > 8 else ""))
            done.append(f"{when} transcript check: {summary}")
        elif ok:
            done.append(f"{when} {tool}: {summary}")
        else:
            broken.append(f"{when} {tool}: {summary}")
    if not rows:
        done.append("no Binrunner runs in this window")
    now = dt.datetime.now()
    md = [f"# Handoff — {name} — {now:%a %b %d %Y, %H:%M}",
          f"Window: since {dt.datetime.fromtimestamp(since):%b %d %H:%M}" + (" (last handoff)" if last and last >= since else f" (last {hours:g} h)"),
          "Lamps: " + (" · ".join(f"{k} {v}" for k, v in sorted(lamps.items())) or "none lit or dark yet"),
          "", "## Done"] + [f"- {d}" for d in done]
    md += ["", "## Broken"] + ([f"- {b}" for b in broken] or ["- nothing"])
    md += ["", "## Waiting on you"] + ([f"- {w}" for w in waiting] or ["- nothing"])
    md += ["", f"_Binrunner · {len(rows)} run(s) read · {round(time.time() - t0, 1)} s_"]
    text = "\n".join(md)
    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{now:%y%m%d-%H%M}_handoff.md")
        open(path, "w").write(text + "\n")
    out = {"project": name, "since": dt.datetime.fromtimestamp(since).isoformat(timespec="minutes"), "lamps": lamps,
           "done": done, "broken": broken, "waiting": waiting, "runs_read": len(rows), "report_file": path, "markdown": text}
    store.log_run(con, "handoff_notes", name, t0, not broken, f"{len(done)} done, {len(broken)} broken, {len(waiting)} waiting",
                  {k: out[k] for k in ("lamps", "done", "broken", "waiting")})
    return out
