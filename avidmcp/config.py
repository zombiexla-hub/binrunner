"""Binrunner settings: environment first, then ~/.binrunner/config.yaml, then the safe default.

    BINRUNNER_WRITE_PROJECTS=MyShow_BR      # env, ':'-separated for lists
    ~/.binrunner/config.yaml:
        write_projects: [~/Documents/Avid Projects/MyShow_BR]   # projects Binrunner may write bins in (default: none)
        deny: [/Volumes/OurNAS]                  # never read or walk these either (network mounts are always denied)
        network: [/Volumes/OurNAS]               # linked media here is flagged as risky too (network mounts always are)
        allow_network: []                        # network mounts Binrunner may read after all
        transcripts: ~/Movies/Binrunner Transcripts
        transcripts_db: null                     # optional SQLite transcript log
        confirm_writes: auto                     # auto | always | never: ask the editor before a gated write (confirm.py)

Defaults are chosen so a fresh install can read but never write: no project may be written in until you
name one.
"""
import os
import subprocess
import time

CONFIG = os.path.expanduser(os.environ.get("BINRUNNER_CONFIG", "~/.binrunner/config.yaml"))
_cache = None
_cache_at = None
_mounts = None
_mounts_at = 0.0
MOUNT_TTL_S = 60
# avxfs is Avid shared storage, acfs is Xsan; FUSE mounts are mostly cloud drives and remote disks
NETWORK_FS = ("smbfs", "afpfs", "nfs", "webdav", "cifs", "nfs4", "avxfs", "acfs")


def _file():
    """The parsed config, read again whenever the file changes: taking a project out of write_projects must work
    without restarting the server. A broken file fails on every call, so it can never widen what Binrunner may do."""
    global _cache, _cache_at
    try:
        st = os.stat(CONFIG)
        at = (CONFIG, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        at = (CONFIG, None, None)
    if _cache is None or at != _cache_at:
        data = {}
        if at[1] is not None:
            try:
                import yaml
                with open(CONFIG) as f:
                    data = yaml.safe_load(f) or {}
            except Exception as e:
                _cache = None
                raise RuntimeError(f"cannot read {CONFIG}: {e}") from e
            if not isinstance(data, dict):
                _cache = None
                raise RuntimeError(f"cannot read {CONFIG}: it must be 'key: value' lines")
        _cache, _cache_at = data, at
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
    if v and not isinstance(v, (list, tuple)):
        raise RuntimeError(f"{key} in {CONFIG} must be a list")
    return [os.path.expanduser(str(p)) for p in (v or []) if p]


def network_mounts():
    """Mount points of network and shared-storage file systems, from `mount`. If `mount` fails, the last known list is
    kept; with none yet, every external volume counts as network until it answers."""
    global _mounts, _mounts_at
    if _mounts is None or time.time() - _mounts_at > MOUNT_TTL_S:
        _mounts_at = time.time()
        try:
            out = subprocess.run(["mount"], capture_output=True, text=True, timeout=5).stdout
        except Exception:                       # a stalled share: exactly when the list must not go empty
            if _mounts is None:
                _mounts_at = 0.0
                return ["/Volumes"]
            return list(_mounts)
        _mounts = []
        for line in out.splitlines():
            # macOS: '//user@nas/share on /Volumes/share (smbfs, nodev, ...)'
            if " on " not in line or "(" not in line:
                continue
            point = line.split(" on ", 1)[1].rsplit(" (", 1)[0]
            fstype = line.rsplit(" (", 1)[1].split(",")[0].strip(" )")
            if fstype in NETWORK_FS or "fuse" in fstype:
                _mounts.append(point)
    return list(_mounts)
