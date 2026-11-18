"""Write guard. Binrunner writes only into an allow-listed SANDBOX project, and only when
Avid is Idle. Real show projects are never write targets.

Allow-list: setting `write_projects` (env BINRUNNER_WRITE_PROJECTS, ':'-separated, or ~/.binrunner/config.yaml).
Default: EMPTY, so a fresh install writes nothing until you name a sandbox project (a copy of your show
project that shares its media). Match is EXACT on the project folder name.

Exports are not writes: check_export allows ANY open project (the editor, 2026-11-09: `output` may run on real
projects). It still needs the API answering and Avid Idle; output itself never writes bins, the NAS or
the Avid projects folder, and never overwrites a file.
"""
import os

from . import config


def write_projects():
    return [os.path.basename(p) for p in config.setting_list("write_projects", [])]


class WriteRefused(PermissionError):
    pass


def project_name(path):
    if not path:
        return ""
    name = os.path.basename(os.path.normpath(path))
    return name[:-4] if name.endswith(".avp") else name


def check_write(client):
    """Return the open project's path, or raise WriteRefused."""
    try:
        app = client.call("GetAppInfo", {}).get("body", {})
        proj = client.call("GetOpenProjectInfo", {}).get("body", {})
    except Exception as e:  # API blocked (modal dialog) or Avid closed
        raise WriteRefused(f"API not answering: {type(e).__name__}")
    busy = app.get("app_busy_status", "Idle")
    path = proj.get("path", "")
    name = project_name(path)
    allowed = write_projects()
    if not allowed:
        raise WriteRefused("no write sandbox configured: set write_projects in ~/.binrunner/config.yaml "
                           "(or BINRUNNER_WRITE_PROJECTS) to the name of a sandbox copy of your project")
    if name not in allowed:
        raise WriteRefused(f"open project {name!r} is not a write sandbox {allowed}")
    if busy not in ("Idle", None):
        raise WriteRefused(f"Avid busy: {busy}")
    return path


def check_export(client):
    """Read-only export gate: any open project, API answering, Avid Idle. Return the project path."""
    try:
        app = client.call("GetAppInfo", {}).get("body", {})
        proj = client.call("GetOpenProjectInfo", {}).get("body", {})
    except Exception as e:  # API blocked (modal dialog) or Avid closed
        raise WriteRefused(f"API not answering: {type(e).__name__}")
    path = proj.get("path", "")
    if not path:
        raise WriteRefused("no project open")
    busy = app.get("app_busy_status", "Idle")
    if busy not in ("Idle", None):
        raise WriteRefused(f"Avid busy: {busy}")
    return path
