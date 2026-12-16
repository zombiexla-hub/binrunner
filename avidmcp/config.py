"""Binrunner settings: environment first, then ~/.binrunner/config.yaml, then the safe default.

    BINRUNNER_WRITE_PROJECTS=MyShow_SANDBOX      # env, ':'-separated for lists
    ~/.binrunner/config.yaml:
        write_projects: [MyShow_SANDBOX]         # projects Binrunner may write bins in (default: none)
        deny: [/Volumes/OurNAS]                  # never read or walk these (default: every network mount)
        network: [/Volumes/OurNAS]               # linked media here is flagged as risky (default: network mounts)
        transcripts: ~/Movies/Binrunner Transcripts
        transcripts_db: null                     # optional SQLite transcript log
        confirm_writes: auto                     # auto | always | never: ask the editor before a gated write (confirm.py)

Defaults are chosen so a fresh install can read but never write: no project is a write sandbox until you
name one.
"""
import os
import subprocess
import time

CONFIG = os.path.expanduser(os.environ.get("BINRUNNER_CONFIG", "~/.binrunner/config.yaml"))
_cache = None
_mounts = None
_mounts_at = 0.0
MOUNT_TTL_S = 60


def _file():
    global _cache
    if _cache is None:
        _cache = {}
        try:
            import yaml
            with open(CONFIG) as f:
                _cache = yaml.safe_load(f) or {}
        except FileNotFoundError:
            pass
        except Exception as e:  # a broken config must not silently widen what Binrunner may do
            raise RuntimeError(f"cannot read {CONFIG}: {e}") from e
    return _cache


def setting(key, default=None):
    """One value: env BINRUNNER_<KEY>, else config.yaml, else default."""
    env = os.environ.get("BINRUNNER_" + key.upper())
    if env is not None:
        return env
    return _file().get(key, default)


def setting_list(key, default=()):
    """A list: env is ':'-separated; config.yaml may give a list or a ':'-separated string."""
    v = setting(key, None)
    if v is None:
        v = default() if callable(default) else default
    if isinstance(v, str):
        v = v.split(":")
    return [os.path.expanduser(str(p)) for p in (v or []) if p]


def network_mounts():
    """Mount points of network file systems (smb, afp, nfs, webdav), from `mount`. Empty if unknown."""
    global _mounts, _mounts_at
    if _mounts is None or time.time() - _mounts_at > MOUNT_TTL_S:
        _mounts, _mounts_at = [], time.time()
        try:
            out = subprocess.run(["mount"], capture_output=True, text=True, timeout=5).stdout
        except Exception:
            out = ""
        for line in out.splitlines():
            # macOS: '//user@nas/share on /Volumes/share (smbfs, nodev, ...)'
            if " on " not in line or "(" not in line:
                continue
            point = line.split(" on ", 1)[1].rsplit(" (", 1)[0]
            fstype = line.rsplit(" (", 1)[1].split(",")[0].strip(" )")
            if fstype in ("smbfs", "afpfs", "nfs", "webdav", "cifs", "nfs4"):
                _mounts.append(point)
    return list(_mounts)
