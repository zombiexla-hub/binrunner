"""Promotion test, part B: planted faults with an answer key.

Copies a project's bins to a scratch dir, runs dailies (baseline), runs it again with NOTHING changed
(control: any new line is a false alarm), then plants every fault with pyavb and runs it a third time.
Each fault must produce a NEW line in the expected section of the morning report. Pass = zero misses
and zero false alarms on the control night.

pyavb-written bins are never handed to Avid (Avid refuses them); they are only read back by Binrunner.
A round-trip check proves each touched bin reads identically after an unchanged pyavb write, so a
"caught" can't be an artefact of the writer.

CLI:  python -m avidmcp.faults --key <faults.yaml> [--work DIR]
"""
import argparse, datetime as dt, json, os, re, shutil, sys, time

import avb, yaml

from . import avb_container, binread, paths
from .replay import run_dailies, matches

SECTIONS = ("problems", "watch", "fyi")


# ------------------------------------------------------------------ pyavb helpers
def _user_mobs(f):
    return [bi.mob for bi in f.content.items if bi.user_placed]


def _all_mobs(f):
    return {str(bi.mob.mob_id): bi.mob for bi in f.content.items}


def _linked_source(mob, mobs, depth=0):
    """First SourceMob under `mob` that carries a linked file locator -> (source mob, [locators])."""
    for t in mob.tracks:
        for sc in binread._source_clips(t.component):
            src = mobs.get(str(sc.property_data.get("mob_id") or ""))
            if src is None:
                continue
            if src.mob_type == "SourceMob":
                d = src.descriptor
                pm = d.property_data.get("physical_media") if d is not None else None
                locs = [l for l in (binread._locators(pm) if pm is not None else [])
                        if (l.property_data.get("path_posix") or "") and not l.property_data["path_posix"].endswith("/")]
                if locs:
                    return src, locs
            if depth < 4:
                r = _linked_source(src, mobs, depth + 1)
                if r:
                    return r
    return None


def _set_path(locs, new):
    for l in locs:
        for k in ("path_posix", "path_utf8", "path"):
            if k in l.property_data and isinstance(l.property_data[k], str):
                l.property_data[k] = new


def _pick(mobs, kind=None, rx=None, pred=None, skip=0):
    hits = [m for m in mobs if (kind is None or binread._kind(m) == kind)
            and (rx is None or re.search(rx, m.name or "", re.I)) and (pred is None or pred(m))]
    if len(hits) <= skip:
        raise LookupError(f"no item for kind={kind} rx={rx} (found {len(hits)})")
    return hits[skip]


def apply_fault(proj_dir, fault):
    """Plant one fault. Returns a dict of what was picked (for the {picked} placeholder)."""
    op = fault["do"]
    if op["op"] == "remove_bin":
        p = os.path.join(proj_dir, op["bin"] + ".avb")
        os.makedirs(os.path.join(proj_dir, "_removed"), exist_ok=True)
        shutil.move(p, os.path.join(proj_dir, "_removed", os.path.basename(p) + ".removed"))
        return {"picked": os.path.basename(op["bin"])}
    path = os.path.join(proj_dir, op["bin"] + ".avb")
    with avb.open(path) as f:
        users, mobs = _user_mobs(f), _all_mobs(f)
        kind = op.get("kind", "clip")
        if op["op"] == "rename":
            m = _pick(users, kind, op.get("match"), skip=op.get("skip", 0))
            old = m.name
            new = op["to"].format(name=old, stem=os.path.splitext(old)[0])
            if op.get("to_sibling"):
                new = _pick(users, kind, op.get("match"), skip=op.get("skip", 0) + 1).name
            m.name = new
            picked = {"picked": new, "was": old}
        elif op["op"] == "mark_in":
            m = _pick(users, "clip", op.get("match"),
                      pred=lambda x: not isinstance((x.attributes or {}).get("_IN"), int) and x.mob_type == "MasterMob")
            m.attributes["_IN"] = int(op.get("frame", 250))
            picked = {"picked": m.name}
        elif op["op"] == "relink":          # change where a clip's linked file is (moved / cloud / NAS)
            def _live(x):
                r = _linked_source(x, mobs)
                return r is not None and os.path.exists(r[1][0].property_data["path_posix"])
            m = _pick(users, kind, op.get("match"), pred=_live, skip=op.get("skip", 0))
            src, locs = _linked_source(m, mobs)
            old = locs[0].property_data["path_posix"]
            _set_path(locs, op["to"].format(basename=os.path.basename(old), home=os.path.expanduser("~")))
            picked = {"picked": m.name, "was": old}
        elif op["op"] == "break_ref":       # point one segment / the clip itself at a mob that exists nowhere
            m = _pick(users, kind, op.get("match"), skip=op.get("skip", 0))
            ghost_id = avb.mobid.MobID.new()
            for t in m.tracks:
                scs = [sc for sc in binread._source_clips(t.component)
                       if not str(sc.property_data.get("mob_id") or "").endswith("00000000.00000000.00000000")]
                for sc in (scs if op.get("all") else scs[:1]):
                    sc.mob_id = ghost_id
                if scs and not op.get("all"):
                    break
            if op.get("rename"):
                m.name = op["rename"].format(name=m.name)
            picked = {"picked": m.name}
        else:
            raise ValueError(f"unknown op {op['op']}")
        tmp = path + ".pyavb"
        f.write(tmp)
    shape = avb_container.check(tmp)
    if not shape["ok"]:                 # a fault must be a planted fact, not a broken container
        os.remove(tmp)
        raise RuntimeError("pyavb wrote a bin Avid would refuse: " + "; ".join(shape["problems"]))
    avb_container.copy_sidecar(path, tmp)   # view state + ATob/ATve type ride along (pyavb writes neither)
    os.replace(tmp, path)
    return picked


def roundtrip_ok(path):
    """An unchanged pyavb write must read back identically through binread AND keep the container
    Avid-shaped (same version, byte order, object count, class sequence and root). The xattr sidecar is
    outside this check: apply_fault copies it, see avb_container.copy_sidecar."""
    a = binread.read_bin(path, with_media=True, with_refs=True)
    tmp = path + ".rt.avb"
    with avb.open(path) as f:
        f.write(tmp)
    b = binread.read_bin(tmp, with_media=True, with_refs=True)
    shape = avb_container.compare_shape(path, tmp)
    os.remove(tmp)
    def strip(s):   # pyavb re-encodes float edit rates (23.077 -> 23.076999999999998): compare to 1e-6
        out = []
        for i in s.items:
            d = i.to_dict()
            try:
                d["edit_rate"] = round(float(d["edit_rate"]), 6)
            except (TypeError, ValueError):
                pass
            out.append(d)
        return out
    ok = not a.error and not b.error and strip(a) == strip(b) and shape["ok"]
    return ok, (a.error or b.error or "; ".join(shape["differences"]))


def _new_lines(rep, base):
    return {s: [x for x in (rep.get(s) or []) if x not in set(base.get(s) or [])] for s in SECTIONS}


def main(argv=None):
    ap = argparse.ArgumentParser(description="planted-fault promotion test")
    ap.add_argument("--key", required=True)
    ap.add_argument("--work")
    a = ap.parse_args(argv)
    key = yaml.safe_load(open(a.key))
    name = key["project"]
    real = os.path.expanduser(key["project_dir"])
    paths.check_read(real)
    work = os.path.expanduser(a.work or f"~/.binrunner/faults/{name}")
    if os.path.isdir(work):
        shutil.rmtree(work)
    root_parent = os.path.join(work, "root")
    proj_dir = os.path.join(root_parent, name)
    shutil.copytree(real, proj_dir, ignore=shutil.ignore_patterns("SearchData", "Statistics", "WaveformCache", "._*"))
    db, reports = os.path.join(work, "faults.db"), os.path.join(work, "reports")
    # warm DB: reuse the replay DB's MXF index + pair cache if present (saves the 30 s scan)
    warm = os.path.expanduser(f"~/.binrunner/replay/{name}/replay.db")
    if os.path.exists(warm):
        import sqlite3
        shutil.copyfile(warm, db)
        con = sqlite3.connect(db)
        con.executescript("DELETE FROM snapshots; DELETE FROM runs;")
        con.commit(); con.close()
    t0 = time.time()
    last = 0.0
    for dp, _, fs in os.walk(proj_dir):
        for fn in fs:
            if fn.endswith(".avb"):
                s = binread.read_bin(os.path.join(dp, fn), with_media=False)
                for it in s.items:
                    if it.kind == "sequence" and it.modified:
                        try:
                            last = max(last, dt.datetime.fromisoformat(it.modified).timestamp())
                        except ValueError:
                            pass
    now = (last + 8 * 3600) if last else time.time()
    print("simulated morning:", dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M"), flush=True)

    # 1. round-trip every bin a fault will write
    rt = {}
    for fl in key["faults"]:
        b = fl["do"].get("bin")
        if b and fl["do"]["op"] != "remove_bin" and b not in rt:
            rt[b] = roundtrip_ok(os.path.join(proj_dir, b + ".avb"))
    print("round-trip:", {k.split('/')[-1]: v[0] for k, v in rt.items()}, flush=True)

    base = run_dailies(root_parent, name, db, reports, now)
    ctrl = run_dailies(root_parent, name, db, reports, now + 3600)
    false_alarms = _new_lines(ctrl, base)
    print("baseline lamp", base.get("lamp"), "control new lines:", {k: len(v) for k, v in false_alarms.items()}, flush=True)

    picks = {}
    for fl in key["faults"]:
        try:
            picks[fl["id"]] = apply_fault(proj_dir, fl)
        except Exception as e:
            picks[fl["id"]] = {"error": f"{type(e).__name__}: {e}"}
    hit = run_dailies(root_parent, name, db, reports, now + 7200)
    new = _new_lines(hit, ctrl)

    rows, claimed = [], set()
    for fl in key["faults"]:
        p = picks[fl["id"]]
        b_ok = rt.get(fl["do"].get("bin"), (True, ""))[0]
        if "error" in p or not b_ok:
            rows.append({"id": fl["id"], "title": fl["title"], "verdict": "INVALID",
                         "why": p.get("error") or "pyavb round-trip changed the bin"}); continue
        exp = dict(fl["expect"])
        if exp.get("contains"):
            exp["contains"] = exp["contains"].format(**{k: re.escape(str(v)) for k, v in p.items()})
        ev = matches(new, exp)
        for e in ev:
            claimed.add(e)
        rows.append({"id": fl["id"], "title": fl["title"], "verdict": "CAUGHT" if ev else "MISS",
                     "picked": p, "evidence": ev[:2]})
    unclaimed = [f"[{s}] {x[:200]}" for s in SECTIONS for x in new[s] if f"[{s}] {x[:220]}" not in claimed]
    v = [r["verdict"] for r in rows]
    fa = sum(len(x) for x in false_alarms.values())
    out = {"project": name, "ran": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "seconds": round(time.time() - t0, 1),
           "roundtrip": {k: v[0] for k, v in rt.items()}, "false_alarms": false_alarms, "faults": rows,
           "unclaimed_new_lines": unclaimed, "lamp_after": hit.get("lamp"),
           "reports": {"baseline": {s: base.get(s) for s in SECTIONS}, "fault_night": {s: hit.get(s) for s in SECTIONS}},
           "simulated_now": now,
           "pass": v.count("MISS") == 0 and v.count("INVALID") == 0 and fa == 0,
           "errors": [r.get("error") for r in (base, ctrl, hit) if r.get("error")]}
    json.dump(out, open(os.path.join(work, "faults_result.json"), "w"), indent=1, default=str)
    L = [f"# Planted faults — {name} — {out['ran']}",
         f"**{v.count('CAUGHT')}/{len(v)} caught, {v.count('MISS')} missed, {v.count('INVALID')} invalid · "
         f"false alarms on the control night: {fa} → {'PASS' if out['pass'] else 'FAIL'}** ({out['seconds']} s)", "",
         "| id | fault | verdict | evidence |", "|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['id']} | {r['title']} | {r['verdict']} | {(r.get('evidence') or [r.get('why', '')])[0][:150] if (r.get('evidence') or r.get('why')) else '—'} |")
    if unclaimed:
        L += ["", f"## New lines no fault claimed ({len(unclaimed)})"] + [f"- {x}" for x in unclaimed[:20]]
    open(os.path.join(work, "faults_scorecard.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))
    return out


if __name__ == "__main__":
    main()
