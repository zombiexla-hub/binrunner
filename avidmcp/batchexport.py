"""batch_export: export a list of cuts from Avid one after the other, and make each platform's upload file from every master.

  stage="plan"     what would be exported and made; nothing starts
  stage="start"    apply=true: runs in the background. Avid is busy while a cut exports. A cut whose master already exists
                   in the outputs folder is not exported again, so a stopped batch picks up where it was.
  stage="status"   how far it is, and what every finished cut measured
  stage="stop"     ends after the cut that is running now
  stage="setting"  apply=true: makes an export setting of another frame size in Avid, copied from one that is there.
Exports go through the `output` tool, one bin at a time, with its checks. Files are never overwritten."""
from __future__ import annotations
import datetime as dt, glob, json, os, re, subprocess, sys, time, uuid

from . import binread, config, deliver, guard, output, project as proj, seqbuild, store

TOOL = "batch_export"
STATE = os.path.expanduser(os.environ.get("BINRUNNER_BATCH", "~/.binrunner/batch"))
STAGE = "MASTER"


def _p(name, what):
    return os.path.join(STATE, f"{name}.{what}")


NO_AVID = "API not answering"                               # how guard.check_write's refusal starts


def playable(f):
    """False for a file an export left half-written (Avid froze or quit): it has no index, so it has no length."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f], capture_output=True, text=True)
    try:
        return out.returncode == 0 and float(out.stdout.strip()) > 0
    except ValueError:
        return False


def masters(folder, sequence):
    """Finished masters of this sequence: <outputs>/<project>/<any day>/<sequence>_MASTER_<YYMMDD>[_vN].mov"""
    pat = re.compile(re.escape(output.version_name(sequence, STAGE, "000000")).replace("000000", r"(\d{6})") + r"(?:_v(\d+))?\.(mov|mxf|mp4)$", re.I)
    out = []
    for f in glob.glob(os.path.join(glob.escape(folder), "*", "*")):
        m = pat.match(os.path.basename(f))
        if m and os.path.getsize(f) > output.HEADER_ONLY and playable(f):
            out.append(((m[1], int(m[2] or 1)), f))
    return [f for _, f in sorted(out)]


def upload_name(master, platform):
    stem = re.sub(r"_MASTER_\d{6}(_v\d+)?$", "", os.path.splitext(os.path.basename(master))[0])
    return os.path.join(os.path.dirname(master), "DELIVER", platform.upper(), f"{stem}_{platform.upper()}.mp4")


def plan(project, sequences=None, bin=None, platforms=None, export_setting=None):
    root = proj.find_project(project)
    name = guard.project_name(root)
    try:
        plats = deliver.platforms_of(platforms)
        folder = output.check_out_dir(os.path.join(output.OUT_ROOT, name))
    except (ValueError, output.OutputRefused) as e:
        return {"ok": False, "stage": "plan", "refused": str(e)}
    names = [sequences] if isinstance(sequences, str) else list(sequences or [])
    if names:
        found = [seqbuild.find_sequence(root, n, bin) for n in names]
    elif bin:
        path = proj.resolve_bin(root, bin)
        found = [(path, i) for i in binread.read_bin(path, with_media=False).to_dict()["items"] if i["kind"] == "sequence"]
    else:
        return {"ok": False, "stage": "plan", "refused": "name the sequences, or a bin to export every sequence in it"}
    rows, seen = [], {}
    for path, it in found:
        if it["name"] in seen and seen[it["name"]] != it["mob_id"]:
            return {"ok": False, "stage": "plan", "refused": f"two sequences are called {it['name']!r}: rename one, or their files get mixed up"}
        if it["name"] in seen:
            continue
        seen[it["name"]] = it["mob_id"]
        have = masters(folder, it["name"])
        rows.append({"sequence": it["name"], "mob_id": it["mob_id"], "bin": os.path.relpath(path, root),
                     "seconds": round(it["length"] / seqbuild.exact_rate(it["edit_rate"]), 1), "master": have[-1] if have else None})
    if not rows:
        return {"ok": False, "stage": "plan", "refused": "that bin holds no sequence"}
    warn = []
    for pf in plats:
        lo, hi = deliver.PRESETS[pf]["min_s"], deliver.PRESETS[pf]["max_s"]
        off = [r["sequence"] for r in rows if not lo <= r["seconds"] <= hi]
        if off:
            warn.append(f"{pf} takes {lo} to {hi} s; outside that: {', '.join(off[:8])}")
    todo = [r for r in rows if not r["master"]]
    if todo and not export_setting:
        warn.append("export_setting is needed for the cuts without a master (Avid's list is read when the batch starts)")
    return {"ok": True, "stage": "plan", "project": name, "cuts": len(rows), "to_export": len(todo), "already_exported": len(rows) - len(todo),
            "platforms": plats, "export_setting": export_setting, "folder": folder, "minutes_of_programme": round(sum(r["seconds"] for r in todo) / 60, 1),
            "warnings": warn, "rows": rows, "next": "stage='start' with apply=true runs it in the background; Avid is busy meanwhile"}


def running(name):
    try:
        pid = int(open(_p(name, "pid")).read())
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        return pid if "avidmcp.batchexport" in cmd else None
    except (OSError, ValueError):
        return None


def _settings():
    from .mcapi import MCAPI
    return MCAPI(timeout=20.0).call("GetListOfExportSettings", {}).get("body", {}).get("setting_names", [])


def start(p, apply):
    if not p["ok"]:
        return p
    if running(p["project"]):
        return {"ok": False, "stage": "start", "refused": "a batch is already running for this project: stage='status' shows it"}
    if p["to_export"]:
        if not p["export_setting"]:
            return {**p, "ok": False, "stage": "start", "refused": "export_setting is needed: the name of an export setting in Avid"}
        if apply:
            try:
                names = _settings()
            except Exception as e:
                return {**p, "ok": False, "stage": "start", "refused": f"Avid does not answer ({type(e).__name__}): open the project in Avid first"}
            if p["export_setting"] not in names:
                return {**p, "ok": False, "stage": "start", "refused": f"Avid has no export setting {p['export_setting']!r}; it has: {names}. "
                        "stage='setting' makes one from any of these (base, export_setting, size, rate); settings belong to the Avid user profile that is open, and one made here is gone after Avid quits"}
    if not apply:
        return {**p, "stage": "start", "applied": False}
    os.makedirs(STATE, exist_ok=True)
    name = p["project"]
    for f in (_p(name, "stop"), _p(name, "halt"), _p(name, "log.jsonl")):
        if os.path.exists(f):
            os.replace(f, f + ".last")
    json.dump(p, open(_p(name, "json"), "w"), indent=1)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([root] + [x for x in [os.environ.get("PYTHONPATH")] if x]))
    with open(_p(name, "out"), "w") as log:
        w = subprocess.Popen([sys.executable, "-m", "avidmcp.batchexport", name], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=env)
    open(_p(name, "pid"), "w").write(str(w.pid))
    return {**{k: v for k, v in p.items() if k != "rows"}, "stage": "start", "applied": True, "next": "stage='status' shows how far it is; stage='stop' ends it after the current cut"}


def status(project):
    name = guard.project_name(proj.find_project(project))
    if not os.path.exists(_p(name, "json")):
        return {"ok": True, "stage": "status", "project": name, "running": False, "note": "no batch has been started for this project"}
    p = json.load(open(_p(name, "json")))
    done = [json.loads(x) for x in open(_p(name, "log.jsonl"))] if os.path.exists(_p(name, "log.jsonl")) else []
    alive = bool(running(name))
    out = {"ok": True, "stage": "status", "project": name, "running": alive, "cuts": p["cuts"], "done": sum(1 for d in done if d["ok"]),
           "failed": [d for d in done if not d["ok"]], "finished": [d for d in done if d["ok"]][-20:], "folder": p["folder"]}
    left = p["cuts"] - len(done)
    if left and not alive and os.path.exists(_p(name, "halt")):
        out["note"] = open(_p(name, "halt")).read() + f" {left} cuts left."
    elif left and not alive:
        out["note"] = f"stopped with {left} cuts left: stage='start' again picks up where it was"
    return out


def stop(project):
    name = guard.project_name(proj.find_project(project))
    if not running(name):
        return {"ok": True, "stage": "stop", "project": name, "running": False, "note": "no batch is running"}
    open(_p(name, "stop"), "w").close()
    return {"ok": True, "stage": "stop", "project": name, "note": "ends after the cut that is running now"}


def one(p, row):
    """Export one cut when it has no master yet, then make its upload files."""
    t0, master = time.time(), row["master"]
    rec = {"sequence": row["sequence"], "export": "already there" if master else "ok"}
    if not master:
        for attempt in range(2):
            r = output.output(p["project"], sequence=row["sequence"], stage=STAGE, export_setting=p["export_setting"], apply_=True, burn_in=False, profile="master")
            if r.get("ok") or r.get("refused"):
                break
            time.sleep(20)                                  # Avid can drop an export that follows another one at once
        if not r.get("ok"):
            return {**rec, "ok": False, "export": r.get("refused") or r.get("problems") or r.get("summary") or "failed"}
        master = r["export_file"]
    rec.update(master=master, uploads=[deliver.encode(master, pf, upload_name(master, pf)) for pf in p["platforms"]])
    return {**rec, "ok": all(u["ok"] or u.get("exists") for u in rec["uploads"]), "seconds": round(time.time() - t0)}


def work(name):
    p, t0, ok = json.load(open(_p(name, "json"))), time.time(), True
    for row in p["rows"]:
        if os.path.exists(_p(name, "stop")):
            break
        try:
            rec = one(p, row)
        except Exception as e:                              # one bad cut never ends the batch
            rec = {"sequence": row["sequence"], "ok": False, "export": f"{type(e).__name__}: {str(e)[:300]}"}
        if str(rec["export"]).startswith(NO_AVID):          # the cuts after this one would all fail the same way
            with open(_p(name, "halt"), "w") as f:
                f.write(f"Avid stopped answering at {rec['sequence']} ({dt.datetime.now():%H:%M}). Restart Avid, make the export setting again, then stage='start' picks up where it was.")
            ok = False
            break
        ok &= rec["ok"]
        with open(_p(name, "log.jsonl"), "a") as f:
            f.write(json.dumps({**rec, "at": dt.datetime.now().isoformat(timespec="seconds")}, default=str) + "\n")
    store.log_run(store.connect(), TOOL, name, t0, ok, f"{len(p['rows'])} cuts, {', '.join(p['platforms']) or 'masters only'}", {"folder": p["folder"]})


# ───────── an export setting of another size ─────────

def settings_files():
    """Avid's user settings files, one a profile, the newest (the profile in use) first."""
    named = config.setting("avid_settings", None)
    if named:
        return [os.path.expanduser(str(named))]
    f = glob.glob("/Users/Shared/AvidMediaComposer/Avid Users/**/* Settings.xml", recursive=True)
    if not f:
        raise RuntimeError("Avid's user settings file was not found; name it as avid_settings in ~/.binrunner/config.yaml")
    return sorted(f, key=os.path.getmtime, reverse=True)


def settings_with(base):
    """The text of the newest settings file that holds the export setting `base`; the newest file when none does."""
    texts = [open(f, errors="replace").read() for f in settings_files()]
    return next((t for t in texts if base in dict(_blocks(t))), texts[0])


def _blocks(xml):
    for m in re.finditer(r'\n    <AvClass id="EXst">', xml):
        end = xml.find("\n    </AvClass>", m.start() + 1)
        b = xml[m.start() + 1:end + len("\n    </AvClass>")]
        n = re.search(r'name="name" type="string">([^<]*)<', b)
        if n:
            yield n[1], b


def _change(block, attr, changes):
    pat = re.compile(r'(<AvProp id="ATTR" name="OMFI:ATTB:Name" type="string">' + re.escape(attr) +
                     r'</AvProp>\s*<AvProp id="ATTR" name="OMFI:ATTB:StringAttribute" type="string">)([^<]*)(</AvProp>)')
    m = pat.search(block)
    if not m:
        raise ValueError(f"that setting holds no {attr}: start from a QuickTime movie setting")
    quoted, j, seen = "&quot;" in m[2], json.loads(m[2].replace("&quot;", '"')), set()
    for q in j["properties"]:
        if q["name"] in changes:
            q["value"] = changes[q["name"]]; seen.add(q["name"])
    if set(changes) - seen:
        raise ValueError(f"that setting holds no {', '.join(sorted(set(changes) - seen))}")
    text = json.dumps(j, separators=(",", ":"))
    return block[:m.start(2)] + (text.replace('"', "&quot;") if quoted else text) + block[m.end(2):]


def setting_doc(xml, base, new, w, h, rate):
    """The XML Avid loads: `base` copied as `new`, with another frame size and rate, and stereo sound."""
    have = dict(_blocks(xml))
    if base not in have:
        raise ValueError(f"no export setting {base!r} in Avid's settings file; it holds: {', '.join(sorted(have))}")
    b = have[base].replace(f'name="name" type="string">{base}<', f'name="name" type="string">{new}<', 1)
    pad = (lambda n: n) if "prores" in b.lower() else (lambda n: (n + 15) // 16 * 16)
    g = __import__("math").gcd(w, h)
    b = _change(b, "AMAFI_1VidoEncoding", {"custom.AspectRatio": f"{w // g}//{h // g}", "descriptor.displaywidth": str(w), "descriptor.displayheight": str(h),
                                          "descriptor.sampledwidth": str(w), "descriptor.sampledheight": str(h), "descriptor.storedwidth": str(pad(w)),
                                          "descriptor.storedheight": str(pad(h)), "descriptor.samplerate": rate})
    b = _change(b, "AMAFI_1AudioCodec", {"custom.MixMode": "2"})
    mark = '<AvClass id="SETG"/>'
    return xml[:xml.index(mark) + len(mark)] + "\n" + b + "\n  </Avid:XMLFileData>\n\n</Avid:StreamItems>\n"


RATES = {"23.976": "24000//1001", "24": "24//1", "25": "25//1", "29.97": "30000//1001", "30": "30//1", "50": "50//1", "59.94": "60000//1001", "60": "60//1"}


def make_setting(base, new, size, rate, apply):
    m = re.fullmatch(r"(\d{3,4})\s*[xX]\s*(\d{3,4})", str(size or "").strip())
    if not (base and new and m) or str(rate) not in RATES:
        return {"ok": False, "stage": "setting", "refused": f"needs base (an export setting in Avid), export_setting (the new name), size such as 1080x1920 and rate ({', '.join(RATES)})"}
    if not re.fullmatch(r"[\w .()+-]{1,60}", new):
        return {"ok": False, "stage": "setting", "refused": "the new name may hold letters, digits, spaces and . ( ) + - _"}
    try:
        doc = setting_doc(settings_with(base), base, new, int(m[1]), int(m[2]), RATES[str(rate)])
    except (ValueError, RuntimeError, OSError) as e:
        return {"ok": False, "stage": "setting", "refused": str(e)}
    todo = {"ok": True, "stage": "setting", "export_setting": new, "copied_from": base, "size": f"{m[1]}x{m[2]}", "rate": str(rate)}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true adds it to Avid's export settings (Avid open)"}
    from .mcapi import MCAPI
    before = _settings()
    if new in before:
        return {**todo, "ok": False, "applied": False, "refused": f"Avid already has an export setting {new!r}"}
    MCAPI(timeout=60.0).call("LoadSetting", {"unique_id": str(uuid.uuid4()), "xml_setting": doc})
    ok = new in _settings()
    return {**todo, "ok": ok, "applied": ok, **({"note": "Avid forgets this setting when it quits: make it again next time"} if ok else {"refused": "Avid took the setting but does not list it"})}


def batch_export(project=None, sequences=None, bin=None, platforms=None, export_setting=None, stage="plan", apply=False, base=None, size=None, rate="23.976"):
    if stage == "setting":
        return make_setting(base, export_setting, size, rate, apply)
    if not project:
        return {"ok": False, "stage": stage, "refused": "name the project"}
    if stage == "status":
        return status(project)
    if stage == "stop":
        return stop(project)
    if stage in ("plan", "start"):
        p = plan(project, sequences, bin, platforms, export_setting)
        return p if stage == "plan" else start(p, apply)
    return {"ok": False, "refused": f"unknown stage {stage!r} (plan, start, status, stop, setting)"}


if __name__ == "__main__":
    work(sys.argv[1])
