"""Where Binrunner may read, and where it may never go.

Phase 1 is read-only (R0). Every filesystem read goes through `check_read()`.
Network shares are denied outright: the reads are cheap for Avid but a
directory walk over SMB can wedge a slow NAS (seen 2026-10-18).
"""
import os

from . import config

DEFAULT_PROJECT_ROOTS = [os.path.expanduser("~/Documents/Avid Projects")]


def deny_list():
    """Never read or walk these. Setting `deny` (env BINRUNNER_DENY, ':'-separated); default = every network
    mount, re-checked every minute so a share mounted after start is still refused."""
    return config.setting_list("deny", config.network_mounts)


class PathRefused(PermissionError):
    pass


def project_roots():
    return config.setting_list("project_roots", DEFAULT_PROJECT_ROOTS)


def _real(p):
    return os.path.realpath(os.path.expanduser(p))


def _lexical_denied(path):
    p = os.path.normpath(os.path.expanduser(str(path)))
    return any(p == os.path.normpath(d) or p.startswith(os.path.normpath(d) + os.sep) for d in deny_list())


def is_denied(path):
    # TEXT check first: resolving a NAS path (realpath stats every component) hangs in kernel state U when the
    # share stalls (2026-11-06: the guard itself wedged a test). Only non-NAS-looking paths get resolved, to
    # catch symlinks that point into a denied volume.
    if _lexical_denied(path):
        return True
    rp = _real(path)
    return any(rp == d or rp.startswith(d.rstrip(os.sep) + os.sep) for d in (os.path.normpath(x) for x in deny_list()))


def check_read(path):
    if is_denied(path):
        raise PathRefused(f"refused: {path} is on a denied volume")
    return path


def inside(path, root):
    rp, rr = _real(path), _real(root)
    return rp == rr or rp.startswith(rr + os.sep)


# Network volumes: linked media here can crash Avid when the share drops (export crash 2026-09-18).
def network_prefixes():
    """Setting `network` (env BINRUNNER_NETWORK); default = the network mounts."""
    return config.setting_list("network", config.network_mounts)


def on_network(path):
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in network_prefixes())


# --- replay hooks (promotion test only; inert unless the env vars are set) -----------------
# BINRUNNER_NOW=<epoch>        the "current" time for age/SLA maths (Attic replay mornings)
# BINRUNNER_ABSENT=<json file> list of {"prefix": str, "if_basename_in": dir?} — paths to treat as
#                              missing, to reconstruct the disk as it was on a past day.
import json as _json, time as _time

_absent_cache = None


def now():
    v = os.environ.get("BINRUNNER_NOW")
    return float(v) if v else _time.time()


def _absent_rules():
    global _absent_cache
    f = os.environ.get("BINRUNNER_ABSENT")
    if not f:
        return []
    if _absent_cache is None or _absent_cache[0] != f:
        try:
            _absent_cache = (f, _json.load(open(f)))
        except Exception:
            _absent_cache = (f, [])
    return _absent_cache[1]


def assume_present_roots():
    """BINRUNNER_ASSUME_PRESENT=<prefix>[:<prefix>]: replay only. Media under these roots that is missing
    TODAY was archived after the show, so on a past day it counts as present (unless an absent rule says not)."""
    return [p for p in os.environ.get("BINRUNNER_ASSUME_PRESENT", "").split(":") if p]


def exists(path):
    """os.path.exists, except for paths a replay declares missing (or archived-since) on that day."""
    for r in _absent_rules():
        if path.startswith(r["prefix"]):
            d = r.get("if_basename_in")
            if not d or os.path.exists(os.path.join(d, os.path.basename(path))):
                return False
    if os.path.exists(path):
        return True
    return any(path.startswith(p) for p in assume_present_roots())


def volume_of(path):
    """'/Volumes/MEDIA_1/x/y.mov' -> 'MEDIA_1' ; None for the boot disk."""
    parts = path.split("/")
    return parts[2] if len(parts) > 3 and parts[1] == "Volumes" else None
