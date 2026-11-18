"""bible_keep (Phase 3, R1): propose bible edits where the project has drifted from its bible. Never applies them.

Proposals (each with the evidence and a YAML snippet to paste):
  tracks      the bible has no track map but the live cut names its tracks -> a map built from those names
  naming      interview / sequence names that break the bible regex -> rename in Avid, or list them as exceptions
  bins        bins at the project root the bible doesn't know -> add to bins.known_loose (or file them)
  cast        transcripts / interview clips whose name matches no cast member or alias -> add an alias
  final       the live cut's name / length differ from show.final_sequence / final_length
Writes a proposal file to ~/.binrunner/reports/<project>/; the bible is edited by the editor (or on his word).
"""
import datetime as dt, os, re, time

import yaml

from . import bible as biblemod, binread, project as proj, store
from .cutwalk import track_info
from .output import find_sequence, fps_of, frames_to_tc
from .turnover import lane_of, _expand

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
STEM = re.compile(r"(\.new\.\d+|\.Transcoded\.\d+|\.\w{3,4})+$")
AVID_SUFFIX = re.compile(r"(\.(Copy|Consolidated|Transcoded|Relinked|Exported|Sub|new)\.\d+)+(_EXPORT|_FINAL)?$")
MACHINE = re.compile(r"^(audio|video|clip|zoom|gmt)\d{6,}|^\d{8,}$|^[A-Za-z0-9_-]{11}$", re.I)


def track_map(tinfo):
    """Named audio tracks -> {'A1-A2': {use, name}} runs of the same lane (unnamed/empty runs dropped)."""
    out, run = {}, None
    labs = sorted((l for l in tinfo if l.startswith("A")), key=lambda l: int(l[1:]))
    for lab in labs + [None]:
        t = tinfo.get(lab) if lab else None
        lane = lane_of(t["name"]) if t and t["name"] else None
        if run and (lane != run["use"] or lab is None):
            key = run["a"] if run["a"] == run["z"] else f"{run['a']}-{run['z']}"
            out[key] = {"use": run["use"], "format": run["format"], "names": run["names"]}
            run = None
        if lane:
            if run is None:
                run = {"use": lane, "a": lab, "z": lab, "format": t["format"], "names": []}
            run["z"] = lab
            run["names"].append(t["name"])
    return out


def cast_keys(cast):
    keys = set()
    for c in cast:
        keys |= {str(c.get("code", "")).lower(), str(c.get("name", "")).lower(), str(c.get("name", "")).split(" ")[0].lower()}
        keys |= {str(a).lower() for a in c.get("aliases") or []}
    return {k for k in keys if len(k) >= 3}


def unmatched_people(names, cast):
    keys = cast_keys(cast)
    out = []
    for n in names:
        low = n.lower()
        if not any(k in low for k in keys) and n not in out:
            out.append(n)
    return out


def bible_keep(project, write_file=True):
    t0 = time.time()
    root = proj.find_project(project)
    name = os.path.basename(root)
    b = biblemod.load(name) or {}
    own = biblemod.load(name, resolve=False) or {}
    props = []

    def prop(area, why, snippet, evidence=None):
        props.append({"area": area, "why": why, "yaml": yaml.safe_dump(snippet, sort_keys=False, allow_unicode=True).strip(),
                      "evidence": evidence or []})
    # final cut + tracks
    try:
        bin_path, item, _ = find_sequence(project)
        fps, nominal = fps_of(item.edit_rate)
        show = b.get("show") or {}
        length = frames_to_tc(item.length, nominal)
        if show.get("final_sequence") and show["final_sequence"] != item.name:
            prop("final", f"the live cut is {item.name}, the bible names {show['final_sequence']}",
                 {"show": {"final_sequence": item.name, "final_length": length}})
        tinfo = track_info(bin_path, item.mob_id)
        own_audio = ((own.get("tracks") or {}).get("audio"))
        if own_audio is not None and not _expand(own_audio):
            tm = track_map(tinfo)
            if tm:
                prop("tracks", "the bible describes the audio tracks in prose; the live cut names them, so turnover_sound "
                     "and cue_sheet can check against a real map", {"tracks": {"audio": tm}},
                     [f"{k}: {', '.join(v['names'])}" for k, v in tm.items()])
    except Exception as e:                      # no cut bin / no sequence: other proposals still run
        props.append({"area": "final", "why": f"could not read the live cut: {type(e).__name__}: {e}", "yaml": "", "evidence": []})
    # naming
    naming = b.get("naming") or {}
    bins = {x["bin"]: x for x in proj.list_bins(root)}
    iv_bin = next((k for k in bins if "INTERVIEWS" in k.upper()), None)
    iv_names = []
    if iv_bin and naming.get("interview"):
        rx = re.compile(naming["interview"])
        items = [i for i in binread.read_bin(bins[iv_bin]["path"], with_media=False).items if i.kind == "clip"]
        iv_names = [i.name for i in items if i.video_tracks]          # same rule as lint: picture interviews only
        bad = sorted({STEM.sub("", n) for n in iv_names if not rx.match(STEM.sub("", n))})
        if bad:
            prop("naming", f"{len(bad)} interview name(s) break `{naming['interview']}`: rename them in Avid, or list them",
                 {"naming": {"interview_exceptions": bad}}, bad)
    cut_bins = [k for k in bins if "CUT" in k.upper() and not bins[k]["trash"]]
    if naming.get("sequence"):
        rx = re.compile(naming["sequence"])
        bad = []
        for k in cut_bins:
            for i in binread.read_bin(bins[k]["path"], with_media=False).items:
                if i.kind == "sequence" and not rx.match(AVID_SUFFIX.sub("", i.name)) and i.name not in bad:
                    bad.append(i.name)
        if bad:
            prop("naming", f"{len(bad)} sequence name(s) in the cut bins break `{naming['sequence']}` (Avid's own "
                 ".Copy/.Consolidated suffixes ignored): rename, or list them", {"naming": {"sequence_exceptions": bad[:20]}}, bad[:20])
    # bins
    bc = b.get("bins") or {}
    known = set(bc.get("known_loose") or []) | set(bc.get("required") or [])
    prefix = bc.get("binrunner_prefix") or "BR "
    loose = sorted(k for k in bins if "/" not in k and k not in known and not k.startswith(prefix) and not bins[k]["trash"])
    if loose:
        prop("bins", f"{len(loose)} bin(s) at the project root the bible doesn't know", {"bins": {"known_loose": sorted(known & set(bc.get('known_loose') or [])) + loose}}, loose)
    # cast
    from .pull import load_transcripts
    people = sorted({STEM.sub("", n) for n in iv_names} | set(load_transcripts(name)))
    machine = [p for p in people if MACHINE.match(p)]
    um = unmatched_people([p for p in people if p not in machine], b.get("cast") or [])
    if um:
        from .pull import _close
        sugg = {}
        for u in um:
            head = re.split(r"[_\s]", u)[0].lower()
            for c in b.get("cast") or []:
                first = str(c.get("name", "")).split(" ")[0].lower()
                if _close(head, first) or (len(head) >= 4 and first.startswith(head)):
                    sugg.setdefault(c.get("name"), []).append(u)
        snippet = {"cast": [{"name": k, "aliases_add": sorted(set(re.sub(r"_\d+$", "", x) for x in v))} for k, v in sugg.items()]}
        rest = [u for u in um if not any(u in v for v in sugg.values())]
        if rest:
            snippet["unmatched"] = rest
        prop("cast", f"{len(um)} interview name(s) match no cast name or alias" + (f"; {len(sugg)} look like a cast member" if sugg else ""),
             snippet, um)
    if machine:
        props.append({"area": "naming", "why": f"{len(machine)} interview-bin clip(s) carry machine names (recorder/Zoom files); "
                      "name them after the person so finds and pulls see them", "yaml": "", "evidence": machine})
    md = [f"# Bible proposals: {name}", "", f"{len(props)} proposal(s). Nothing is applied: paste what you agree with into "
          f"`~/.binrunner/bibles/{name}.yaml` (copy on the NAS: `_tools/avid-mcp/bibles/`).", ""]
    for i, p in enumerate(props, 1):
        md += [f"## {i}. {p['area']}: {p['why']}"]
        if p["evidence"]:
            md += [f"- {e}" for e in p["evidence"][:12]]
        if p["yaml"]:
            md += ["```yaml", p["yaml"], "```"]
        md.append("")
    md.append(f"_Binrunner bible_keep · proposals only · {round(time.time() - t0, 1)} s_")
    text = "\n".join(md)
    path = None
    if write_file:
        d = os.path.join(REPORT_DIR, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{dt.datetime.now():%y%m%d-%H%M}_bible_proposals.md")
        open(path, "w", encoding="utf-8").write(text + "\n")
    store.log_run(store.connect(), "bible_keep", name, t0, True, f"{len(props)} proposals", {})
    return {"project": name, "proposals": props, "report_file": path, "seconds": round(time.time() - t0, 1)}
