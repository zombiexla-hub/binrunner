"""Which Media Composer is installed, and was Binrunner tested on it.

Binrunner reads Avid's bin files and uses a local API that Avid does not document. Either can change with any Media
Composer release. `status` reports three things so a change shows up before a write does:

  tested          is the installed version one Binrunner was run against (TESTED below)
  api_schema_from the Media Composer build `binrunner-setup` extracted the API schema from; after an update it no
                  longer matches and setup has to run again (--force)
  api_missing     API methods Binrunner calls that the extracted schema does not have, with the tools that need them
"""
import json, os, plistlib

from . import config

APP = "/Applications/Avid Media Composer/AvidMediaComposer.app"

# major.minor of CFBundleShortVersionString ("26.8.0.58987" is Media Composer 2026.8) -> what was run on it
TESTED = {"26.8": "macOS 26, Apple silicon: bin reads and writes, live API, exports"}

# module -> (tools it serves, API methods it calls). tests/test_compat.py checks this against the source.
USES = {
    "sense": ("status and the idle check before every write", ["GetAppInfo", "GetListOfWindows", "GetOpenProjectInfo"]),
    "guard": ("the write guard (right project open, Avid idle)", ["GetAppInfo", "GetOpenProjectInfo"]),
    "openbins": ("open_bins", ["GetListOfWindows"]),
    "avidoffline": ("dailies_report (Avid's own offline answer, when Avid is open)", ["GetMobInfo"]),
    "pull": ("pull", ["CloseBin", "CreateBin", "CreateSubClip", "GetListOfBinItems", "GetListOfWindows", "OpenBin"]),
    "groups": ("group_pair", ["CloseBin", "CreateBin", "CreateSubClip", "DoCommand", "GetAppInfo", "GetListOfBinItems",
                              "GetListOfWindows", "MakeActiveWindow", "OpenBin", "SelectMobsInBin"]),
    "multigroup": ("group_angles, link_media", ["CloseBin", "CreateBin", "CreateSubClip", "LinkFile", "OpenBin"]),
    "versioncut": ("version_cut", ["CloseBin", "GetListOfWindows", "MoveBinItems", "OpenBin"]),
    "notesin": ("notes_in", ["AddMarkers", "CloseBin", "CreateBin", "DuplicateBinItems", "GetListOfBinItems",
                             "GetListOfWindows", "GetMarkers", "MoveBinItems", "OpenBin", "SetMobInfo"]),
    "projtidy": ("project_tidy, label_sequences", ["CloseBin", "CreateBin", "MoveBinItems", "OpenBin", "SetMobInfo"]),
    "aafexports": ("tidy_exports", ["CloseBin", "CreateBin", "MoveBinItems", "OpenBin"]),
    "online": ("online_cleanup", ["CloseBin", "CreateBin", "DuplicateBinItems", "GetAppInfo", "GetMobTrackInfo",
                                  "MoveBinItems", "OpenBin", "SetMobInfo"]),
    "papercutin": ("paper_cut_in, stringout (markers and opening the new bin)", ["AddMarkers", "CloseBin", "GetListOfWindows",
                                                                                 "GetMarkers", "OpenBin"]),
    "output": ("output, turnover_package", ["CloseBin", "ExportFile", "GetAppInfo", "GetListOfExportSettings",
                                            "GetListOfWindows", "OpenBin"]),
}


def app_path():
    return os.path.expanduser(config.setting("avid_app", APP) or APP)


def app_version(app=None):
    """CFBundleShortVersionString of the installed Media Composer, or None when it is not there."""
    try:
        with open(os.path.join(app or app_path(), "Contents", "Info.plist"), "rb") as f:
            return str(plistlib.load(f).get("CFBundleShortVersionString") or "") or None
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def major_minor(v):
    return ".".join((v or "").split(".")[:2])


def _schema_dir():
    ps = os.path.expanduser(config.setting("protoset", "~/.binrunner/mcapi/mcapi.protoset"))
    return os.path.dirname(ps), ps


def schema_source():
    """What `binrunner-setup` recorded next to the schema: {"media_composer": ..., "methods": n} or None."""
    try:
        return json.load(open(os.path.join(_schema_dir()[0], "source.json")))
    except (OSError, ValueError):
        return None


def schema_methods():
    """Method names of the MCAPI service in the extracted schema, or None when there is no schema."""
    try:
        from google.protobuf import descriptor_pb2
        fds = descriptor_pb2.FileDescriptorSet.FromString(open(_schema_dir()[1], "rb").read())
    except Exception:
        return None
    return {m.name for fd in fds.file for sv in fd.service if sv.name == "MCAPI" for m in sv.method}


def record_source(out_dir, app, n_methods):
    """Called by binrunner-setup after it writes the schema."""
    rec = {"media_composer": app_version(app), "app": app, "methods": n_methods}
    with open(os.path.join(out_dir, "source.json"), "w") as f:
        json.dump(rec, f, indent=1)
    return rec


def missing_methods(have):
    """API methods Binrunner calls that are not in `have` -> {method: [tools]}."""
    out = {}
    for mod, (tools, methods) in USES.items():
        for m in methods:
            if m not in have:
                out.setdefault(m, []).append(tools)
    return {m: sorted(set(t)) for m, t in sorted(out.items())}


def check(app=None):
    v = app_version(app)
    src, have = schema_source(), schema_methods()
    has_schema = os.path.exists(_schema_dir()[1])
    out = {"media_composer": v, "tested": bool(v) and major_minor(v) in TESTED, "tested_versions": sorted(TESTED),
           "api_schema_from": (src or {}).get("media_composer"), "api_missing": missing_methods(have) if have is not None else None,
           "notes": []}
    n = out["notes"]
    if v is None:
        n.append("Media Composer not found on this machine: bin and file tools only.")
    elif not out["tested"]:
        n.append(f"Media Composer {v} is not a tested version (tested: {', '.join(sorted(TESTED))}). Use the read-only "
                 "tools first. Try any write on a sandbox copy and open the result in Avid before you trust it.")
    if v and not has_schema:
        n.append("No API schema yet: run `binrunner-setup`. Live-session tools are unavailable until then.")
    elif v and has_schema and have is None:
        n.append("The API schema file cannot be read: run `binrunner-setup --force`.")
    elif v and has_schema and not src:
        n.append("The API schema has no recorded source version: run `binrunner-setup --force` once to record it.")
    elif v and src and src.get("media_composer") != v:
        n.append(f"The API schema was extracted from Media Composer {src.get('media_composer')}; {v} is installed. "
                 "Run `binrunner-setup --force`.")
    if out["api_missing"]:
        n.append("This Media Composer's API lacks methods Binrunner calls (api_missing): the tools listed there will "
                 "fail. Everything that only reads bin files still works.")
    return out
