"""Problems found by the outside review of 2026-12-24. Offline: temp folders, fake bins, no Avid."""
import os, types

import pytest

from avidmcp import aafexports, binread, config, project, projtidy


def snap(path="x", items=(), error=""):
    return types.SimpleNamespace(path=path, items=list(items), error=error)


@pytest.fixture
def show(tmp_path, monkeypatch):
    """A real show project (not a duplicate) with one loose bin that reads as empty."""
    root = tmp_path / "MyShow"
    (root / "CUTS").mkdir(parents=True)
    for rel in ("CUTS/CURRENT CUT", "CUTS/OLD CUTS", "INTERVIEWS"):
        (root / f"{rel}.avb").write_text("x")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "")
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", str(tmp_path))
    monkeypatch.setattr(project, "find_project", lambda p: str(tmp_path / p))
    monkeypatch.setattr(projtidy, "_avid_running", lambda: False)
    monkeypatch.setattr(binread, "read_bin", lambda p, **k: snap(p))
    return root


def test_tidy_files_never_moves_bins_of_a_real_project(show):
    out = projtidy.project_tidy("MyShow", True, "files")
    assert out["ok"] is False and out["refused"]
    assert (show / "INTERVIEWS.avb").exists() and not (show / "_BINRUNNER").exists()


def test_tidy_files_still_works_in_the_duplicate(show, monkeypatch):
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "MyShow")
    assert projtidy.project_tidy("MyShow", True, "files")["ok"]
    assert (show / "_BINRUNNER" / "INTERVIEWS.avb").exists()


def test_tidy_unknown_stage_is_refused(show, monkeypatch):
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "MyShow")
    out = projtidy.project_tidy("MyShow", True, "filez")
    assert out["ok"] is False and "stage" in out["refused"]


def test_a_bin_that_cannot_be_read_is_not_an_empty_bin(show, monkeypatch):
    monkeypatch.setattr(binread, "read_bin", lambda p, **k: snap(p, error="ValueError: bad" if "INTERVIEWS" in p else ""))
    p = projtidy.plan("MyShow")
    assert not [f for f in p["files"] if f["bin"] == "INTERVIEWS"]
    assert any("INTERVIEWS" in n for n in p["notes"])
    for read in (projtidy._items, aafexports._seqs):
        with pytest.raises(RuntimeError):
            read(str(show / "INTERVIEWS.avb"))


def test_label_plan_refuses_to_give_two_cuts_one_name(show, monkeypatch):
    seq = lambda n: types.SimpleNamespace(kind="sequence", name=n, mob_id=n, color="", modified="")
    monkeypatch.setattr(binread, "read_bin", lambda p, **k: snap(p, [seq("v3"), seq("v4")] if "CURRENT" in p else []))
    monkeypatch.setattr(projtidy, "norm_id", lambda m: m)
    with pytest.raises(ValueError, match="2 sequences"):
        projtidy.label_plan("MyShow", "Show", "261224")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    f = tmp_path / "config.yaml"
    monkeypatch.setattr(config, "CONFIG", str(f))
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.delenv("BINRUNNER_WRITE_PROJECTS", raising=False)
    return f


def test_broken_config_keeps_failing(cfg):
    cfg.write_text("confirm_writes: always\ndeny: [/a\n")
    for _ in range(2):
        with pytest.raises(RuntimeError):
            config.setting("confirm_writes")


def test_config_edits_take_effect_without_a_restart(cfg):
    cfg.write_text("write_projects: [Box]\n")
    assert config.setting_list("write_projects") == ["Box"]
    cfg.write_text("write_projects: []\n"); os.utime(cfg, ns=(1, 1))
    assert config.setting_list("write_projects") == []


def test_a_mapping_is_not_a_list_of_projects(cfg):
    cfg.write_text("write_projects: {MyShow: false}\n")
    with pytest.raises(RuntimeError):
        config.setting_list("write_projects")


def test_mounts_are_kept_when_mount_fails(monkeypatch):
    monkeypatch.setattr(config, "_mounts", ["/Volumes/NAS"])
    monkeypatch.setattr(config, "_mounts_at", 0.0)

    def boom(*a, **k):
        raise config.subprocess.TimeoutExpired("mount", 5)
    monkeypatch.setattr(config.subprocess, "run", boom)
    assert config.network_mounts() == ["/Volumes/NAS"]
