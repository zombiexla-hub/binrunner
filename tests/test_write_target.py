"""With only the duplicate project open, no writer may touch the real project. Offline: a fake API and empty bins."""
import os, types

import pytest

from avidmcp import mcapi, multigroup, project, projtidy, server


@pytest.fixture
def rig(tmp_path, monkeypatch):
    for n in ("MyShow", "MyShow_BR"):
        (tmp_path / n).mkdir()
        (tmp_path / n / f"{n}.avp").write_text("")
        (tmp_path / n / "CURRENT CUT.avb").write_text("x")
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "MyShow_BR")
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", str(tmp_path))
    monkeypatch.setattr("avidmcp.writer.LOCK", str(tmp_path / "w.lock"))
    monkeypatch.setattr(project, "find_project", lambda p: str(tmp_path / p))
    calls = []

    class Fake:
        def __init__(self, *a, **k): pass

        def call(self, m, b=None, h=None):
            calls.append(m)
            return {"body": {"path": str(tmp_path / "MyShow_BR") + "/"} if m == "GetOpenProjectInfo" else {}}

    monkeypatch.setattr(mcapi, "MCAPI", Fake)
    monkeypatch.setattr(multigroup, "MCAPI", Fake)
    return types.SimpleNamespace(root=tmp_path, calls=calls)


READS = {"GetAppInfo", "GetOpenProjectInfo"}


def test_label_sequences_refuses_the_real_project(rig, monkeypatch):
    applied = []
    monkeypatch.setattr(projtidy, "label_plan", lambda *a, **k: [])
    monkeypatch.setattr(projtidy, "apply_labels", lambda c, steps, root: applied.append(1) or [])
    out = server.label_sequences("MyShow", "S", "261224", apply=True)
    assert out["ok"] is False and "MyShow_BR" in out["refused"]
    assert not applied and set(rig.calls) <= READS
    assert server.label_sequences("MyShow_BR", "S", "261224", apply=True)["ok"] and applied


def test_link_media_refuses_the_real_project(rig):
    out = multigroup.link_media("MyShow", [], apply_=True)
    assert out["ok"] is False and "MyShow_BR" in out["refused"]
    assert set(rig.calls) <= READS
