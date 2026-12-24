"""Write guard. Binrunner writes only into an allow-listed DUPLICATE project, and only when
Avid is Idle. Real show projects are never write targets.

Allow-list: setting `write_projects` (env BINRUNNER_WRITE_PROJECTS, ':'-separated, or ~/.binrunner/config.yaml).
Default: EMPTY, so a fresh install writes nothing until you name a duplicate project (a copy of your show
project that shares its media). Each entry is that copy's folder path, or its bare folder name when it is the only
project with that name in `project_roots`. Either way the FOLDER has to match: a project with the same name
somewhere else is refused.

Exports are not writes: check_export allows ANY open project (the editor, 2026-11-09: `output` may run on real
projects). It still needs the API answering and Avid Idle; output closes the cut's bin (Avid saves it), moves Avid's
.Exported copies to the AAF EXPORTS bin, and never overwrites an exported file.
"""
import os

from . import config, paths


def write_projects():
    """The allow-list as configured: folder paths and bare names."""
    return [e for e in config.setting_list("write_projects", []) if e.strip()]


class WriteRefused(PermissionError):
    pass


def check_version():
    """Avid does not document the API or the bin format, and any release can change them: a Media Composer version
    Binrunner was never run on gets no writes and no exports unless the editor accepts that in the settings."""
    from . import compat
    v = compat.app_version()
    if v and compat.major_minor(v) not in compat.TESTED and str(config.setting("allow_untested_version", False)).lower() != "true":
        raise WriteRefused(f"Media Composer {v} has not been tested with Binrunner (tested: {', '.join(sorted(compat.TESTED))}). "
                           "Reading works; to try writing on a duplicate project set allow_untested_version: true")


def project_name(path):
    if not path:
        return ""
    name = os.path.basename(os.path.normpath(path))
    return name[:-4] if name.endswith(".avp") else name


def _folder(path):
    path = os.path.normpath(os.path.expanduser(path))
    return os.path.dirname(path) if path.endswith(".avp") else path


def _same_folder(a, b):
    a, b = _folder(a), _folder(b)
    try:
        return os.path.samefile(a, b)
    except OSError:
        return a == b


def may_write(folder):
    """Is this project FOLDER on the allow-list?"""
    if not folder:
        return False
    for e in write_projects():
        if os.sep in e:
            if _same_folder(e, folder):
                return True
            continue
        homes = [os.path.join(os.path.expanduser(r), e) for r in paths.project_roots()]
        real = [h for h in homes if os.path.isdir(h)] or homes[:1]
        if len(real) == 1 and _same_folder(real[0], folder):      # two projects with this name: say which by path
            return True
    return False


def why_not(folder):
    return (f"{_folder(folder)} is not a project Binrunner may write in {write_projects()}. To allow it, put that folder path in "
            "write_projects. It must be a copy, not your real project" if folder else "no project open")


def check_write(client, project):
    """Return the open project's path, or raise WriteRefused. `project` is the project the caller is about to
    change, as a folder path (a name could mean another copy): the duplicate project being open is not enough, it must be that project."""
    check_version()
    try:
        app = client.call("GetAppInfo", {}).get("body", {})
        proj = client.call("GetOpenProjectInfo", {}).get("body", {})
    except Exception as e:  # API blocked (modal dialog) or Avid closed
        raise WriteRefused(f"API not answering: {type(e).__name__}")
    busy = app.get("app_busy_status", "Idle")
    path = proj.get("path", "")
    name = project_name(path)
    if not write_projects():
        raise WriteRefused("no duplicate project set up for writing: set write_projects in ~/.binrunner/config.yaml "
                           "(or BINRUNNER_WRITE_PROJECTS) to the folder path of a duplicate of your project")
    if not may_write(path):
        raise WriteRefused("open project " + why_not(path) if path else "no project open")
    if not project or os.sep not in project or not _same_folder(path, project):
        same = project and project_name(project) == name
        raise WriteRefused(f"open project is {_folder(path) if same else repr(name)}, not "
                           f"{project if same else repr(project_name(project))}")
    if busy not in ("Idle", None):
        raise WriteRefused(f"Avid busy: {busy}")
    return path


def check_export(client, project=None):
    """Export gate: any open project, API answering, Avid Idle; with `project` (a folder), it must be the one open.
    Return the project path."""
    check_version()
    try:
        app = client.call("GetAppInfo", {}).get("body", {})
        proj = client.call("GetOpenProjectInfo", {}).get("body", {})
    except Exception as e:  # API blocked (modal dialog) or Avid closed
        raise WriteRefused(f"API not answering: {type(e).__name__}")
    path = proj.get("path", "")
    if not path:
        raise WriteRefused("no project open")
    if project and not _same_folder(path, project):
        raise WriteRefused(f"open project is {_folder(path)}, not {_folder(project)}")
    busy = app.get("app_busy_status", "Idle")
    if busy not in ("Idle", None):
        raise WriteRefused(f"Avid busy: {busy}")
    return path
