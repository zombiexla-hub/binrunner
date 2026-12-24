"""Write-guard tests."""
import os, sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp.guard import project_name, check_write, check_export, may_write, WriteRefused


class Fake:
    def __init__(self, path, busy=None):
        self.path, self.busy = path, busy

    def call(self, m, b):
        if m == "GetAppInfo":
            return {"body": {"app_busy_status": self.busy} if self.busy else {}}
        return {"body": {"path": self.path}}


P = "/Users/x/Documents/Avid Projects/"


@pytest.fixture(autouse=True)
def roots(monkeypatch):
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", P)


def refused(fake, project=None):
    try:
        check_write(fake, project or fake.path)
    except WriteRefused:
        return True
    return False


def test_names():
    assert project_name(P + "PilotShow_BR/") == "PilotShow_BR"
    assert project_name(P + "PilotShow_BR/PilotShow_BR.avp") == "PilotShow_BR"


def test_duplicate_allowed():
    assert check_write(Fake(P + "PilotShow_BR/"), P + "PilotShow_BR")


def test_others_refused():
    for p in ("PilotShow/", "AVIDMCP_TEST/", "OLD_TEST/", "PilotShow_BR_old/", ""):
        assert refused(Fake(P + p if p else "")), p


def test_busy_refused():
    assert refused(Fake(P + "PilotShow_BR/", busy="ModalDialog"))


def test_duplicate_open_but_another_project_asked_for():
    # The duplicate being open must not let a writer change a different project's bins.
    box = Fake(P + "PilotShow_BR/")
    for other in ("PilotShow", P + "PilotShow", "/Volumes/other/PilotShow_BR", "pilotshow_br", "PilotShow_BR"):
        assert refused(box, other), other
    for empty in ("", None):
        try:
            check_write(box, empty); assert False, repr(empty)
        except WriteRefused:
            pass


def test_folder_path_or_avp_path():
    root = P + "PilotShow_BR"
    assert check_write(Fake(root + "/"), root)
    assert check_write(Fake(root + "/PilotShow_BR.avp"), root)


def test_allow_list_entry_may_be_a_folder_path(monkeypatch):
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", P + "Box/")
    assert check_write(Fake(P + "Box/"), P + "Box")
    assert refused(Fake(""), "Box")


def _show(folder):
    folder.mkdir(parents=True)
    return str(folder)


def test_a_copy_with_the_same_name_is_not_the_original(tmp_path, monkeypatch):
    real, copy = _show(tmp_path / "Avid Projects" / "MyShow"), _show(tmp_path / "Drive" / "MyShow")
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", str(tmp_path / "Avid Projects"))
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", copy)
    assert check_write(Fake(copy + "/"), copy)
    assert refused(Fake(real + "/"), real)          # the original is open
    assert refused(Fake(copy + "/"), real)          # the copy is open, the plan was made on the original
    assert refused(Fake(copy + "/"), "MyShow")      # a bare name does not say which one


def test_a_bare_name_must_be_the_only_one(tmp_path, monkeypatch):
    a = _show(tmp_path / "A" / "Box")
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", f"{tmp_path / 'A'}:{tmp_path / 'B'}")
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "Box")
    assert may_write(a) and not may_write(_show(tmp_path / "Elsewhere" / "Box"))
    b = _show(tmp_path / "B" / "Box")
    assert not may_write(a) and not may_write(b)


def test_every_writer_names_its_project():
    import ast, glob
    pkg = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "avidmcp")
    seen = 0
    for f in glob.glob(os.path.join(pkg, "*.py")):
        for n in ast.walk(ast.parse(open(f).read())):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "check_write":
                seen += 1
                assert len(n.args) == 2, f"{os.path.basename(f)}:{n.lineno} does not say which project it writes to"
    assert seen >= 10


def test_export_any_project():
    # output may run on real projects (the editor, 2026-11-09); writes stay duplicate-project-only
    for p in ("PilotShow/", "OLD_TEST/", "PilotShow_BR/"):
        assert check_export(Fake(P + p)), p
        if p != "PilotShow_BR/":
            assert refused(Fake(P + p)), p


def test_export_refusals():
    for f in (Fake(""), Fake(P + "PilotShow/", busy="ModalDialog")):
        try:
            check_export(f); assert False
        except WriteRefused:
            pass
