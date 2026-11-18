#!/usr/bin/env python3
"""Spike-day runner (runsheet v2). Each spike appends PASS/FAIL + evidence to out/spike_results.md
and dumps raw JSON to out/spike/<n>_*.json.  Usage: spike_day.py <1|2|4|5|6|7|8|9|all> [--fire]
Writes (4,5,6 --fire) refuse to run unless the open project is AVIDMCP_TEST and Avid is Idle."""
import json, os, sys, time, glob, shutil, subprocess, datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp.mcapi import MCAPI

ROOT = os.path.expanduser("~/dev/avid-mcp")
OUT = os.path.join(ROOT, "out", "spike"); os.makedirs(OUT, exist_ok=True)
RESULTS = os.path.join(ROOT, "out", "spike_results.md")
TEST_PROJECT = "AVIDMCP_TEST"
WORKING = os.environ.get("BINRUNNER_SPIKE_MEDIA", os.path.expanduser("~/Movies/Binrunner Spike Media"))
SPIKE_BIN = "AVIDMCP_SPIKE"
c = MCAPI()


def dump(name, obj):
    with open(os.path.join(OUT, name + ".json"), "w") as f:
        json.dump(obj, f, indent=2, default=str)


def record(n, ok, note):
    line = f"- {datetime.datetime.now():%Y-%m-%d %H:%M} spike {n}: **{'PASS' if ok else 'FAIL'}** {note}"
    print(line)
    with open(RESULTS, "a") as f:
        f.write(line + "\n")


def safe(method, body=None):
    try:
        r = c.call(method, body or {})
        err = r.get("header", {}).get("error", {})
        return r, err.get("command_error_type", "NoError") in ("NoError", None), err
    except Exception as e:
        return {"exception": f"{type(e).__name__}: {e}"}, False, str(e)[:200]


def guard():
    app, ok1, _ = safe("GetAppInfo")
    proj, ok2, _ = safe("GetOpenProjectInfo")
    busy = app.get("body", {}).get("app_busy_status", "Idle")
    path = proj.get("body", {}).get("path", "")
    if TEST_PROJECT not in path or busy not in ("Idle", None):
        sys.exit(f"GUARD: refusing writes. project path={path!r} busy={busy!r} (need {TEST_PROJECT}, Idle)")
    return path


def s1():
    r, ok, err = safe("Echo")
    dump("1_echo", r)
    refl = subprocess.run(["grpcurl", "-plaintext", "127.0.0.1:9100", "list"], capture_output=True, text=True)
    dump("1_reflection", {"rc": refl.returncode, "out": refl.stdout, "err": refl.stderr})
    record(1, ok, f"Echo without token {'answered' if ok else 'failed: ' + str(err)}; reflection "
                  f"{'ON' if refl.returncode == 0 else 'off (protoset extraction covers it)'}; schema: 70 methods from binary")


def s2():
    names = ["GetAppInfo", "GetHostInfo", "GetOpenProjectInfo", "GetListOfWindows", "GetListOfSequenceTemplates",
             "GetListOfLinkSettings", "GetListOfImportSettings", "GetMediaVolumeList", "GetViewerMobs"]
    res = {n: safe(n) for n in names}
    proj = res["GetOpenProjectInfo"][0].get("body", {}).get("path", "")
    res["GetBins"] = safe("GetBins", {})
    cmds = safe("GetListOfCommands", {"onlyEnabled": False})
    dump("2_reads", {k: v[0] for k, v in res.items()}); dump("2_commands", cmds[0])
    passed = [k for k, v in res.items() if v[1]]
    ncmd = len(cmds[0].get("body", {}).get("commands", []))
    record(2, len(passed) >= 4, f"{len(passed)}/{len(res)} reads OK ({', '.join(passed)}); "
                                f"GetListOfCommands → {ncmd} commands; project={proj!r}")


def s4():
    proj = guard()
    folder = os.path.dirname(proj) if proj.endswith(".avp") else proj
    r, ok, err = safe("CreateBin", {"folder_path": "", "bin_name": SPIKE_BIN, "option": "FloatBin"})
    dump("4_createbin", r)
    time.sleep(2)
    hits = glob.glob(os.path.join(folder, "**", SPIKE_BIN + ".avb"), recursive=True)
    binpath = hits[0] if hits else os.path.join(folder, SPIKE_BIN + ".avb")
    links = {}
    for f in sorted(glob.glob(WORKING + "/*.mov")):
        links[os.path.basename(f)] = safe("LinkFile", {"file_path": f, "destination_bin": binpath})[0]
    dump("4_link", links)
    items, ok3, _ = safe("GetListOfBinItems", {"bin_path": binpath, "bin_flags": ["AllTypes"]})
    dump("4_items", items)
    mob = next((v.get("body", {}).get("mob_id") for v in links.values() if v.get("body", {}).get("mob_id")), None)
    mk = safe("AddMarker", {"mob_id": mob, "track_label": {"type": "TRACKTYPE_PICTURE", "number": 1}, "offset": 120, "length": 1,
                            "comment": "avid-mcp spike 4", "color": "Cyan", "name": "SPIKE", "user": "avid-mcp"})[0] if mob else {}
    got = safe("GetMarkers", {"mob_id": mob})[0] if mob else {}
    dump("4_marker", {"add": mk, "get": got})
    nlinked = sum(1 for v in links.values() if v.get("body", {}).get("mob_id"))
    record(4, ok and nlinked > 0 and bool(got.get("body")),
           f"CreateBin {'ok' if ok else err}; linked {nlinked}/{len(links)}; marker read-back {'yes' if got.get('body') else 'no'}")
    return binpath


def s5(binpath=None):
    proj = guard()
    folder = os.path.dirname(proj) if proj.endswith(".avp") else proj
    hits = glob.glob(os.path.join(folder, "**", SPIKE_BIN + ".avb"), recursive=True)
    binpath = binpath or (hits[0] if hits else os.path.join(folder, SPIKE_BIN + ".avb"))
    t = safe("GetListOfSequenceTemplates")[0].get("body", {})
    tmpl = t.get("active_setting") or (t.get("setting_names") or [""])[0]
    r, ok, err = safe("CreateSequence", {"templateName": tmpl, "binPath": binpath, "name": "SPIKE_SEQ_01"})
    seqs = safe("GetListOfBinItems", {"bin_path": binpath, "bin_flags": ["sequences"]})[0]
    dump("5_sequence", {"template": t, "create": r, "seqs": seqs})
    record(5, ok and bool(r.get("body", {}).get("mobId")),
           f"CreateSequence template={tmpl!r} → {'mobId ' + r['body']['mobId'] if ok and r.get('body') else err}")


def s6(fire=False):
    cmds = safe("GetListOfCommands", {"onlyEnabled": False})[0].get("body", {}).get("commands", [])
    hits = [x for x in cmds if any(k in x.get("name", "").lower() for k in ("group", "multigroup", "autosync"))]
    dump("6_group_commands", hits)
    note = f"{len(hits)} group-ish commands: " + "; ".join(f"{h.get('name')}#{h.get('commandId')}" for h in hits[:8])
    if fire and hits:
        guard()
        gid = next((h["commandId"] for h in hits if h.get("name", "").lower().startswith("group clips")), hits[0]["commandId"])
        en = safe("IsCommandsEnabled", {"commandsId": [gid]})[0]
        r, ok, err = safe("DoCommand", {"commandId": gid})
        dump("6_fire", {"enabled": en, "do": r})
        note += f" | DoCommand({gid}) {'ok — check for the Group dialog' if ok else err}"
    record(6, bool(hits), note)


def s7():
    import avb
    proj = safe("GetOpenProjectInfo")[0].get("body", {}).get("path", "")
    src = sorted(glob.glob(os.path.join(os.path.dirname(proj) if proj.endswith('.avp') else proj, "*.avb")))
    src = [s for s in src if "PYAVB" not in s]
    if not src:
        return record(7, False, "no .avb found in test project")
    dst = src[0].replace(".avb", "_PYAVB_COPY.avb")
    with avb.open(src[0]) as f:
        n = len(list(f.content.mobs)); f.write(dst)
    record(7, os.path.exists(dst), f"pyavb read {os.path.basename(src[0])} ({n} mobs) → wrote {os.path.basename(dst)}; "
                                   f"the editor: open it in Avid and report clean/broken")


def s8():
    out = {}
    for port in (4920, 4930):
        for host in ("[::1]", "127.0.0.1"):
            p = subprocess.run(["curl", "-sv", "-m", "3", f"http://{host}:{port}/"], capture_output=True, text=True)
            out[f"{host}:{port}"] = (p.stderr[-800:], p.stdout[:400])
    dump("8_gateway", out)
    record(8, True, "gateway probed: " + "; ".join(f"{k} {'up' if 'Connected' in v[0] else 'down'}" for k, v in out.items()))


def s9(seconds=600):
    """Poll GetListOfWindows + lsof every 2s; the editor opens/closes/tabs bins meanwhile."""
    log = []
    end = time.time() + seconds
    while time.time() < end:
        w = safe("GetListOfWindows")[0].get("body", {}).get("windows", [])
        ls = subprocess.run("lsof -c AvidMedia 2>/dev/null | grep -i '\\.avb' | awk '{print $NF}' | sort -u",
                            shell=True, capture_output=True, text=True).stdout.split("\n")
        log.append({"t": time.time(), "windows": [(x.get("name"), x.get("type"), x.get("visibility", False)) for x in w],
                    "lsof_avb": [l for l in ls if l]})
        time.sleep(2)
    dump("9_openbin_log", log)
    record(9, True, f"{len(log)} samples logged; compare window list vs lsof against the editor's open/close notes")


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    fire = "--fire" in sys.argv
    if which == "all":
        s1(); s2(); s8()
        if "--writes" in sys.argv:
            bp = s4(); s5(bp); s6(fire)
    else:
        {"1": s1, "2": s2, "4": s4, "5": s5, "6": lambda: s6(fire), "7": s7, "8": s8, "9": s9}[which]()
