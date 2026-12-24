"""Settings precedence and safe defaults (no Avid)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import config, guard


def test_env_beats_file_beats_default(monkeypatch):
    f = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
    f.write("write_projects: [FromFile_BR]\ntranscripts: ~/T\n")
    f.close()
    monkeypatch.setattr(config, "CONFIG", f.name)
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.delenv("BINRUNNER_WRITE_PROJECTS", raising=False)
    assert guard.write_projects() == ["FromFile_BR"]
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "A_BR:B_BR")
    assert guard.write_projects() == ["A_BR", "B_BR"]
    assert config.setting("missing_key", "d") == "d"


def test_fresh_install_writes_nothing(monkeypatch):
    monkeypatch.setattr(config, "CONFIG", "/nonexistent.yaml")
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.delenv("BINRUNNER_WRITE_PROJECTS", raising=False)

    class Fake:
        def call(self, m, b):
            return {"body": {"path": "/Users/x/Documents/Avid Projects/AnyShow/"}} if m != "GetAppInfo" else {"body": {}}
    try:
        guard.check_write(Fake(), 'X')
        assert False, "a fresh install must refuse every write"
    except guard.WriteRefused as e:
        assert "no duplicate project set up for writing" in str(e)


def test_network_mount_parse(monkeypatch):
    out = ("/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
           "//me@nas._smb._tcp.local/Media on /Volumes/Media Share (smbfs, nodev, nosuid, mounted by me)\n"
           "nas:/export on /Volumes/nfs1 (nfs)\n"
           "/dev/disk5s2 on /Volumes/MEDIA_1 (apfs, local, nodev, nosuid, journaled)\n")

    class R:
        stdout = out
    monkeypatch.setattr(config.subprocess, "run", lambda *a, **k: R())
    monkeypatch.setattr(config, "_mounts", None)
    assert config.network_mounts() == ["/Volumes/Media Share", "/Volumes/nfs1"]
