"""Where Binrunner may not go: network mounts always, the editor's own list on top, links followed, case ignored."""
import os, subprocess, types

import pytest

from avidmcp import config, musicreg, paths, server


@pytest.fixture
def net(monkeypatch):
    monkeypatch.setattr(config, "network_mounts", lambda: ["/Volumes/Share"])
    for k in ("DENY", "NETWORK", "ALLOW_NETWORK"):
        monkeypatch.delenv("BINRUNNER_" + k, raising=False)


def test_own_list_adds_to_the_network_mounts(net, monkeypatch, tmp_path):
    monkeypatch.setenv("BINRUNNER_DENY", str(tmp_path / "private"))
    monkeypatch.setenv("BINRUNNER_NETWORK", "/Volumes/Slow")
    assert paths.is_denied("/Volumes/Share/x") and paths.is_denied(tmp_path / "private" / "y")
    assert paths.on_network("/Volumes/Share/x.mov") and paths.on_network("/Volumes/Slow/x.mov")
    assert paths.is_denied("/volumes/SHARE/x") and not paths.is_denied("/Volumes/Shared/x")
    monkeypatch.setenv("BINRUNNER_ALLOW_NETWORK", "/Volumes/Share")
    assert not paths.is_denied("/Volumes/Share/x")


def test_links_do_not_get_around_either_list(net, monkeypatch, tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "real")
    monkeypatch.setenv("BINRUNNER_DENY", str(tmp_path / "alias"))            # the list itself may name a link
    assert paths.is_denied(tmp_path / "real" / "x")
    monkeypatch.delenv("BINRUNNER_DENY")
    monkeypatch.setenv("BINRUNNER_NETWORK", str(tmp_path / "real"))
    assert paths.on_network(str(tmp_path / "alias" / "x.mov"))


def test_mount_types_and_a_failing_mount(monkeypatch):
    out = ("//u@nas/s on /Volumes/S (smbfs, nodev)\nnexis on /Volumes/N (avxfs, x)\ncloud on /Volumes/C (macfuse, x)\n"
           "/dev/disk4 on /Volumes/USB (apfs, local)\n")
    monkeypatch.setattr(config, "_mounts", None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=out))
    assert config.network_mounts() == ["/Volumes/S", "/Volumes/N", "/Volumes/C"]

    def stalled(*a, **k):
        raise subprocess.TimeoutExpired("mount", 5)
    monkeypatch.setattr(subprocess, "run", stalled)
    monkeypatch.setattr(config, "_mounts_at", 0.0)
    assert config.network_mounts() == ["/Volumes/S", "/Volumes/N", "/Volumes/C"]
    monkeypatch.setattr(config, "_mounts", None)
    assert config.network_mounts() == ["/Volumes"]
    monkeypatch.setattr(config, "_mounts", None)


def test_homebrew_is_on_the_path_once(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/usr/local/bin")
    server.tool_path(); server.tool_path()
    assert os.environ["PATH"] == "/usr/bin:/usr/local/bin:/opt/homebrew/bin"


def test_youtube_lookup_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("BINRUNNER_YOUTUBE_LOOKUP", "false")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("went online"))
    assert musicreg._oembed("abc") is None
