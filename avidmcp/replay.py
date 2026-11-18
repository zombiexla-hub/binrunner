"""Promotion test, part A: replay a finished show from Avid's Attic.

Avid keeps old copies of every bin in the Attic (`<bin>/<bin>.N`, N = save count). This rebuilds the
project as it stood at the end of each editing session, runs the Night AE's dailies_report on it
("the morning after"), and scores the reports against an answer key of things that really went
wrong on the show (dates + the rule that should have caught each one).

Isolation: every run happens on COPIES under a work dir (default ~/.binrunner/replay/<project>),
with its own store DB and report dir. The Attic and the real project are only read.

Known limits (reported in the scorecard, never hidden):
  * the Attic keeps the last N versions of a bin (30 on the editor's M4), so a busy bin's early history is
    gone; a checkpoint where a bin existed but no version survives counts it as UNKNOWN (coverage < 100%)
  * media on disk is today's media; `disk_history` in the key reconstructs known past states
    (files that had moved) for the incidents that depend on them
  * the Attic does not record bin folders or deletions; folders come from the final project tree,
    and a bin that is not in the final project lives from its first save to the end of the session
    of its last save

CLI:  python -m avidmcp.replay --key <answer key.yaml> [--work DIR] [--gap-min 90] [--only N]
"""
import argparse, datetime as dt, json, os, re, shutil, subprocess, sys, time

import yaml

from . import paths

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- attic inventory
def inventory(attic_bins):
    """{bin name: [(version, mtime, path), ...] sorted by version}"""
    inv = {}
    for b in sorted(os.listdir(attic_bins)):
        d = os.path.join(attic_bins, b)
        if b.startswith(".") or not os.path.isdir(d):
            continue
        vs = []
        for f in os.listdir(d):
            m = re.match(re.escape(b) + r"\.(\d+)$", f)
            if m:
                p = os.path.join(d, f)
                vs.append((int(m.group(1)), os.stat(p).st_mtime, p))
        if vs:
            inv[b] = sorted(vs)
    return inv


def final_tree(project_dir):
    """bin basename -> relative path (no .avb) in the final project; Trash bins map to the root."""
    out = {}
    for dp, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in ("SearchData", "Statistics", "WaveformCache")]
        for f in files:
            if f.endswith(".avb") and not f.startswith("._"):
                rel = os.path.relpath(os.path.join(dp, f), project_dir)[:-4]
                base = os.path.basename(rel)
                if rel.startswith("Trash" + os.sep):
                    out.setdefault(base, base)
                else:
                    out[base] = rel
    return out


def sessions(inv, gap_min):
    """Editing sessions = clusters of saves with gaps < gap_min. Checkpoint = last save + 1 min."""
    ts = sorted(t for vs in inv.values() for _, t, _ in vs)
    out, start = [], ts[0]
    for a, b in zip(ts, ts[1:] + [None]):
        if b is None or b - a > gap_min * 60:
            out.append({"start": start, "end": a, "checkpoint": a + 60})
            start = b
    return out


def state_at(inv, tree, sess):
    """Which version of each bin stands at the checkpoint; which bins are unknown."""
    cp, s0 = sess["checkpoint"], sess["start"]
    take, unknown = {}, []
    for b, vs in inv.items():
        before = [v for v in vs if v[1] <= cp]
        in_final = b in tree
        if not before:
            if vs[0][0] > 1 and in_final:
                unknown.append(b)          # existed (pruned history) but no surviving version yet
            continue
        if not in_final and vs[-1][1] < s0:
            continue                       # renamed/deleted bin: gone after the session of its last save
        take[b] = before[-1]
    return take, unknown


# ---------------------------------------------------------------- one morning (subprocess)
def _materialise(take, tree, proj_dir, avp_src):
    if os.path.isdir(proj_dir):
        shutil.rmtree(proj_dir)
    os.makedirs(proj_dir)
    shutil.copy2(avp_src, os.path.join(proj_dir, os.path.basename(avp_src)))
    for b, (v, t, p) in take.items():
        rel = tree.get(b, b)
        dst = os.path.join(proj_dir, rel + ".avb")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(p, dst)


def _absent_for(key, when):
    rules = []
    for r in key.get("disk_history") or []:
        a = _ts(r.get("from")) or 0
        z = _ts(r.get("until")) or 9e12
        if a <= when < z:
            rules.append({"prefix": r["prefix"], "if_basename_in": r.get("if_basename_in")})
    return rules


def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dt.datetime):
        return v.timestamp()
    return dt.datetime.fromisoformat(str(v)).timestamp()


def run_dailies(root_parent, name, db, reports, now, absent_file=None, timeout=900, assume_present=None):
    """dailies_report in a child process with an isolated env. Returns its JSON (or an error dict)."""
    env = dict(os.environ, BINRUNNER_PROJECT_ROOTS=root_parent, BINRUNNER_DB=db, BINRUNNER_REPORTS=reports,
               BINRUNNER_NOW=str(now), BINRUNNER_NO_LIVE="1", PYTHONPATH=HERE)
    if absent_file:
        env["BINRUNNER_ABSENT"] = absent_file
    if assume_present:
        env["BINRUNNER_ASSUME_PRESENT"] = ":".join(assume_present)
    code = ("import json,sys; from avidmcp.dailies import dailies_report; from avidmcp.lint import lint_project\n"
            f"r = dailies_report({name!r}); r['lint'] = lint_project({name!r}).get('findings', [])\n"
            "print('@@JSON@@' + json.dumps(r, default=str))")
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=timeout)
    for line in p.stdout.splitlines():
        if line.startswith("@@JSON@@"):
            return json.loads(line[8:])
    return {"error": (p.stderr or p.stdout)[-1500:], "lamp": "ERROR"}


# ---------------------------------------------------------------- scoring
def matches(report, exp):
    """Lines in report[section] (and lint findings) that satisfy one expectation."""
    secs = exp.get("section", "problems")
    secs = [secs] if isinstance(secs, str) else secs
    rule, contains = exp.get("rule"), exp.get("contains")
    hits = []
    for s in secs:
        for line in report.get(s) or []:
            if (not rule or line.startswith(rule) or f"{rule} ·" in line) and (not contains or re.search(contains, line, re.I)):
                hits.append(f"[{s}] {line[:220]}")
    return hits


def score(key, mornings):
    rows = []
    for inc in key.get("incidents") or []:
        a, z = _ts(inc["window"][0]), _ts(inc["window"][1])
        happened = _ts(inc.get("happened"))
        inside = [m for m in mornings if a <= m["checkpoint"] <= z]
        need = inc.get("bins")   # the incident lives in these bins; a checkpoint without any of them can't show it
        if need:
            inside = [m for m in inside if any(n in b for b in m.get("bin_names", []) for n in need)]
        flagged = [m for m in inside if matches(m["report"], inc["expect"])]
        if not inside:
            verdict = "NOT_RECONSTRUCTABLE"
        elif flagged:
            verdict = "CAUGHT" if (happened is None or flagged[0]["checkpoint"] <= happened) else "CAUGHT_LATE"
        elif inc.get("detectable") is False:
            verdict = "OUT_OF_SCOPE"
        else:
            verdict = "MISS"
        rows.append({"id": inc["id"], "title": inc["title"], "verdict": verdict,
                     "checkpoints_in_window": len(inside),
                     "first_flag": _fmt(flagged[0]["checkpoint"]) if flagged else None,
                     "evidence": (matches(flagged[0]["report"], inc["expect"])[:2] if flagged else []),
                     "note": inc.get("why_not_detectable") if inc.get("detectable") is False else None,
                     "coverage_in_window": [m["coverage"] for m in inside]})
    return rows


def _fmt(t):
    return dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Attic replay promotion test")
    ap.add_argument("--key", required=True)
    ap.add_argument("--work")
    ap.add_argument("--gap-min", type=float, default=90)
    ap.add_argument("--only", type=int, help="run only the first N checkpoints (smoke)")
    ap.add_argument("--fresh", action="store_true", help="drop the replay DB (rebuilds media index)")
    a = ap.parse_args(argv)
    key = yaml.safe_load(open(a.key))
    name = key["project"]
    attic = os.path.expanduser(key["attic"])
    real = os.path.expanduser(key["project_dir"])
    for p in (attic, real):
        paths.check_read(p)
    work = os.path.expanduser(a.work or f"~/.binrunner/replay/{name}")
    root_parent = os.path.join(work, "root")
    proj_dir = os.path.join(root_parent, name)
    db, reports = os.path.join(work, "replay.db"), os.path.join(work, "reports")
    os.makedirs(reports, exist_ok=True)
    if a.fresh and os.path.exists(db):
        os.remove(db)
    elif os.path.exists(db):   # keep the MXF index + pair cache; every replay starts with no history
        import sqlite3
        con = sqlite3.connect(db)
        con.executescript("DELETE FROM snapshots; DELETE FROM runs;")
        con.commit(); con.close()
    avp = next(os.path.join(real, f) for f in os.listdir(real) if f.endswith(".avp"))

    inv = inventory(os.path.join(attic, "Bins"))
    tree = final_tree(real)
    sess = sessions(inv, a.gap_min)
    if a.only:
        sess = sess[:a.only]
    mornings, t_all = [], time.time()
    for i, s in enumerate(sess, 1):
        take, unknown = state_at(inv, tree, s)
        _materialise(take, tree, proj_dir, avp)
        absent = _absent_for(key, s["checkpoint"])
        af = None
        if absent:
            af = os.path.join(work, "absent.json")
            json.dump(absent, open(af, "w"))
        t0 = time.time()
        rep = run_dailies(root_parent, name, db, reports, s["checkpoint"], af,
                          assume_present=[os.path.expanduser(p) for p in key.get("media_roots_then") or []])
        cov = round(len(take) / max(1, len(take) + len(unknown)), 2)
        m = {"n": i, "checkpoint": s["checkpoint"], "when": _fmt(s["checkpoint"]), "bins": len(take),
             "bin_names": sorted(take),
             "unknown_bins": unknown, "coverage": cov, "absent_rules": len(absent),
             "seconds": round(time.time() - t0, 1),
             "report": {k: rep.get(k) for k in ("lamp", "problems", "watch", "ready", "notes", "fyi", "error")}}
        mornings.append(m)
        print(f"[{i}/{len(sess)}] {m['when']}  bins {len(take):2d}  cov {cov:.0%}  lamp {rep.get('lamp')}  "
              f"P{len(rep.get('problems') or [])} W{len(rep.get('watch') or [])}  {m['seconds']}s", flush=True)

    rows = score(key, mornings)
    out = {"project": name, "ran": _fmt(time.time()), "checkpoints": len(mornings),
           "seconds": round(time.time() - t_all, 1), "attic_bins": len(inv),
           "attic_versions": sum(len(v) for v in inv.values()), "incidents": rows, "mornings": mornings,
           "errors": [m["when"] for m in mornings if m["report"].get("error")]}
    json.dump(out, open(os.path.join(work, "replay_result.json"), "w"), indent=1, default=str)
    md = scorecard_md(out)
    open(os.path.join(work, "replay_scorecard.md"), "w").write(md)
    print(md)
    return out


def scorecard_md(out):
    v = [r["verdict"] for r in out["incidents"]]
    miss = v.count("MISS")
    L = [f"# Attic replay — {out['project']} — {out['ran']}",
         f"{out['checkpoints']} session checkpoints from {out['attic_versions']} Attic versions of {out['attic_bins']} bins · "
         f"{out['seconds']} s · run errors: {len(out['errors'])}",
         f"**Incidents: {v.count('CAUGHT')} caught in time, {v.count('CAUGHT_LATE')} late, {miss} missed, "
         f"{v.count('NOT_RECONSTRUCTABLE')} not reconstructable, {v.count('OUT_OF_SCOPE')} out of scope (bin-blind) → "
         f"{'PASS' if miss == 0 and not out['errors'] else 'FAIL'}**", "",
         "| id | incident | verdict | first flag | coverage |", "|---|---|---|---|---|"]
    for r in out["incidents"]:
        cov = f"{min(r['coverage_in_window']):.0%}–{max(r['coverage_in_window']):.0%}" if r["coverage_in_window"] else "—"
        L.append(f"| {r['id']} | {r['title']} | {r['verdict']} | {r['first_flag'] or '—'} | {cov} |")
    L += ["", "## Mornings", "| # | checkpoint | bins | coverage | lamp | problems | watch |", "|---|---|---|---|---|---|---|"]
    for m in out["mornings"]:
        r = m["report"]
        L.append(f"| {m['n']} | {m['when']} | {m['bins']} | {m['coverage']:.0%} | {r.get('lamp')} | "
                 f"{len(r.get('problems') or [])} | {len(r.get('watch') or [])} |")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
