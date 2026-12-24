"""Write confirm gates: for every tool that changes a project, WHEN a call writes and the ONE LINE the editor is
asked to confirm, built from the tool's own plan (see confirm.py for the mechanism and the confirm_writes setting).

Each function here is a resolver for that tool's `confirmed` parameter; its arguments are the tool's own, by name.
Not gated on purpose: prep_media (new media files outside any project), output and turnover_package (exports),
transcribe / speech_index / speakers / voice_split / sound_tags (background jobs that never touch a bin).
"""
import datetime as _dt
import hashlib
import json
import os

from mcp.server.mcpserver import Context, Elicit

from . import confirm
from .confirm import Confirm, Skip

Ask = Elicit[Confirm] | Skip


def _n(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _some(names, k=3):
    names = [str(x) for x in names]
    return ", ".join(names[:k]) + (f" +{len(names) - k} more" if len(names) > k else "")


def bins_stamp(project):
    """Changes whenever a bin file of the project changes (name, size or modified time)."""
    from . import project as proj
    root = proj.find_project(project)
    h = hashlib.sha1()
    for dp, dn, fs in os.walk(root):
        dn.sort()
        for fn in sorted(fs):
            if fn.endswith(".avb") and not fn.startswith("._"):
                st = os.stat(os.path.join(dp, fn))
                h.update(f"{os.path.relpath(os.path.join(dp, fn), root)}|{st.st_mtime_ns}|{st.st_size}\n".encode())
    return h.hexdigest()


def _seen(tool, key, line, plan):
    """A plan-only call just worked out a slow plan: keep its line for the confirm that follows. Best effort."""
    try:
        confirm.note(tool, key(), line(plan), plan.get("project") if isinstance(plan, dict) else None, confirm.plan_id(plan))
    except Exception:
        pass


# ---- tidy_exports ------------------------------------------------------------------------------------------------
def _tidy_exports_line(p):
    moves = {b: v for b, v in sorted(p.get("would_move", {}).items()) if v}
    n = sum(len(v) for v in moves.values())
    if not n:
        return None
    return (f"move {n} '.Exported' cop{'y' if n == 1 else 'ies'} to {p['dest']!r} from "
            + ", ".join(f"{b} ({len(v)})" for b, v in moves.items()))


def tidy_exports(project: str, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import aafexports
        return aafexports.tidy_exports(project, False)
    return confirm.ask(ctx, "tidy_exports", apply, project, plan, _tidy_exports_line)


# ---- version_cut -------------------------------------------------------------------------------------------------
def _version_cut_line(p):
    mv = [m["name"] for m in p.get("move", [])]
    if not mv:
        return None
    return (f"move {_n(len(mv), 'superseded sequence')} from CURRENT CUT to OLD CUTS ({_some(mv)}); "
            f"stays: {_some(p.get('keep', [])) or 'nothing'}")


def version_cut(project: str, keep, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import versioncut
        return versioncut.version_cut(project, keep, False)
    return confirm.ask(ctx, "version_cut", apply, project, plan, _version_cut_line)


# ---- group_pair (slow plan: audio sync) --------------------------------------------------------------------------
def _group_pair_line(p):
    jobs = p.get("jobs", [])
    if not jobs:
        return None
    return (f"build {_n(len(jobs), 'music group')} with their subclips in bin {p.get('dest_bin')!r} "
            f"({_some(j['original'] for j in jobs)}); {len(p.get('skipped', []))} skipped")


def _group_pair_key(project, bin, only, dest_bin):
    return lambda: ("pair", project, bin, tuple(only or ()), dest_bin, bins_stamp(project))


def group_pair(project: str, bin, only, dest_bin, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import groups
        return groups.group_pair(project, bin, only, dest_bin, False)
    return confirm.ask(ctx, "group_pair", apply, project, plan, _group_pair_line,
                       reuse=_group_pair_key(project, bin, only, dest_bin))


def saw_group_pair(project, bin, only, dest_bin, plan):
    _seen("group_pair", _group_pair_key(project, bin, only, dest_bin), _group_pair_line, plan)


# ---- group_angles (slow plan: audio sync) ------------------------------------------------------------------------
def _group_angles_line(p):
    jobs = p.get("jobs", [])
    if not jobs:
        return None
    return (f"build {_n(len(jobs), 'angle group')} with their subclips in bin {p.get('dest_bin')!r} "
            f"({_some(j['setup'] for j in jobs)}); {len(p.get('skipped', []))} skipped")


def _group_angles_key(project, bin, setups, dest_bin):
    return lambda: ("angles", project, bin, json.dumps(setups, sort_keys=True, default=str), dest_bin,
                    bins_stamp(project))


def group_angles(project: str, bin, setups, dest_bin, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import multigroup
        return multigroup.group_angles(project, bin, setups, dest_bin, False)
    return confirm.ask(ctx, "group_angles", apply, project, plan, _group_angles_line,
                       reuse=_group_angles_key(project, bin, setups, dest_bin))


def saw_group_angles(project, bin, setups, dest_bin, plan):
    _seen("group_angles", _group_angles_key(project, bin, setups, dest_bin), _group_angles_line, plan)


# ---- link_media --------------------------------------------------------------------------------------------------
def _link_media_line(p):
    n = p.get("files", 0)
    if not n:
        return None
    bad = len(p.get("refused") or [])
    return f"AMA-link {_n(n, 'file')} into bin {p.get('bin')!r}" + (f"; {_n(bad, 'file')} refused" if bad else "")


def link_media(project: str, files, bin, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import multigroup
        return multigroup.link_media(project, files, bin, False)
    return confirm.ask(ctx, "link_media", apply, project, plan, _link_media_line)


# ---- notes_in ----------------------------------------------------------------------------------------------------
def _notes_in_line(p):
    return (f"duplicate {p['sequence']!r} as {p['copy_name']!r} into bin {p['dest_bin']!r} and add "
            f"{_n(len(p.get('markers', [])), 'locator')} to the copy (the original is not marked)")


def notes_in(project: str, notes_file, sequence, author, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import notesin
        return notesin.plan(project, notes_file, sequence, author)
    return confirm.ask(ctx, "notes_in", apply, project, plan, _notes_in_line)


# ---- pull --------------------------------------------------------------------------------------------------------
def _pull_line(p):
    jobs = p.get("jobs", [])
    if not jobs:
        return None
    return f"make {_n(len(jobs), 'subclip')} for {p.get('query')!r} in bin {p.get('dest_bin')!r}"


def pull(project: str, query, who, context_s, max_bites, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import pull as pl
        return pl.plan(project, query, who, context_s, max_bites)
    return confirm.ask(ctx, "pull", apply, project, plan, _pull_line)


# ---- project_tidy ------------------------------------------------------------------------------------------------
def _project_tidy_line(stage):
    def line(p):
        if "error" in p:
            return None
        if stage == "items":
            steps = p.get("items", [])
            if not steps:
                return None
            return (f"{_n(len(steps), 'move')} between bins: "
                    + _some((f"{_n(len(s['mob_ids']), 'item')} from {s['from']} to {s['to']}" for s in steps), 4))
        if stage == "files":
            files = p.get("files", [])
            if not files:
                return None
            return (f"move {_n(len(files), 'bin file')} into folders (Avid closed): "
                    + _some((f"{f['bin']} to {f['to_folder']}" for f in files), 4))
        return None
    return line


def project_tidy(project: str, apply: bool, stage, old_cuts_from, file_into_archive, keep_root, live_cut, ctx: Context) -> Ask:
    def plan():
        from . import projtidy
        return projtidy.project_tidy(project, False, stage, old_cuts_from=old_cuts_from or (),
                                     file_into_archive=file_into_archive or (), keep_root=keep_root or (), live_cut=live_cut)
    return confirm.ask(ctx, "project_tidy", apply, project, plan, _project_tidy_line(stage))


# ---- label_sequences ---------------------------------------------------------------------------------------------
def _label_sequences_line(p):
    ch = p.get("changes", [])
    if not ch:
        return None
    ren = [c for c in ch if c["name"] != c["new_name"]]
    return (f"colour {_n(len(ch), 'sequence')} in {_n(len({c['bin'] for c in ch}), 'bin')}, renaming {len(ren)}"
            + (f" ({_some(c['name'] + ' to ' + c['new_name'] for c in ren)})" if ren else ""))


def label_sequences(project: str, show, last_change, finals, initials, apply: bool, ctx: Context) -> Ask:
    def plan():
        from . import projtidy
        return {"changes": projtidy.label_plan(project, show, last_change, finals or (), initials or "")}
    return confirm.ask(ctx, "label_sequences", apply, project, plan, _label_sequences_line)


# ---- online_cleanup (stage=duplicate writes whatever `apply` says; the edit plan is a slow scratch edit) ---------
def _online_duplicate_line(p):
    return f"duplicate {p['source']!r} as {p['online']!r} into bin {p['bin']!r} (the original is untouched)"


def _online_edit_line(p):
    if p.get("refused") or "lane_moves" not in p or not p.get("ok"):
        return None      # refused, or a gate failed: the tool reports it and writes nothing
    d = p.get("discards") or {}
    shape = p.get("track_shape") or {}
    return (f"edit {p['online']!r} in {p['bin']}: {_n(len(p['lane_moves'].get('moved', [])), 'lane move')}; discard "
            f"{_n(len(d.get('muted_clips', [])), 'muted clip')}, {_n(len(d.get('muted_tracks', [])), 'muted track')}, "
            f"{len(d.get('hidden_video', []))} hidden video, {_n(d.get('locators', 0), 'locator')}; tracks added "
            f"{len(shape.get('added', []))}, dropped {len(shape.get('dropped', []))} (a backup is kept)")


def _online_edit_key(project, sequence, online, day):
    return lambda: ("edit", project, sequence, online, day, bins_stamp(project))


def online_cleanup(project: str, stage, apply: bool, sequence, online, day, ctx: Context) -> Ask:
    if stage == "duplicate":
        def plan():
            from .online import _online_name
            from .output import find_sequence
            d = day or _dt.date.today().strftime("%y%m%d")
            item = find_sequence(project, sequence)[1]
            return {"source": item.name, "online": _online_name(item.name, d), "bin": f"BR ONLINE {d}"}
        return confirm.ask(ctx, "online_cleanup", True, project, plan, _online_duplicate_line)

    def plan():
        from . import online as oc
        return oc.online_cleanup(project, sequence=sequence, stage="edit", apply=False, day=day, online=online)
    return confirm.ask(ctx, "online_cleanup", stage == "edit" and apply, project, plan, _online_edit_line,
                       reuse=_online_edit_key(project, sequence, online, day))


def saw_online_edit(project, sequence, online, day, plan):
    _seen("online_cleanup", _online_edit_key(project, sequence, online, day), _online_edit_line, plan)


# ---- paper_cut_in / stringout (stage=plan never touches a project; build and markers do) --------------------------
def _cut_line(p):
    if not p.get("ok") or p.get("refused"):
        return None      # the tool reports why
    if p.get("stage") == "build":
        return (f"write the new bin {p['bin']!r} with sequence {p['sequence']!r} "
                f"({_n(p['bites'], 'bite')}, {p['frames']} frames; Avid closed)")
    if p.get("stage") == "markers":
        return f"add {_n(p['markers'], 'cut-in marker')} to {p['sequence']!r} in {p['bin']!r}"
    return None


def paper_cut_in(project: str, plan_file, stage, apply: bool, name, run, source_bin, tsv, max_lead,
                 ctx: Context) -> Ask:
    def plan():
        from . import papercutin
        return papercutin.paper_cut_in(project, plan_file, stage, False, name, run, source_bin, tsv, max_lead)
    return confirm.ask(ctx, "paper_cut_in", apply and stage in ("build", "markers"), project, plan, _cut_line)


def stringout(project: str, query, who, stage, apply: bool, name, max_bites, run, ctx: Context) -> Ask:
    def plan():
        from . import papercutin
        return papercutin.stringout(project, query, who, stage, False, name, max_bites, run)
    return confirm.ask(ctx, "stringout", apply and stage in ("build", "markers"), project, plan, _cut_line)
