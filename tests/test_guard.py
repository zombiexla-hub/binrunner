"""Write-guard tests. Run: .venv/bin/python tests/test_guard.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp.guard import project_name, check_write, check_export, WriteRefused


class Fake:
    def __init__(self, path, busy=None):
        self.path, self.busy = path, busy

    def call(self, m, b):
        if m == "GetAppInfo":
            return {"body": {"app_busy_status": self.busy} if self.busy else {}}
        return {"body": {"path": self.path}}


P = "/Users/x/Documents/Avid Projects/"


def refused(fake):
    try:
        check_write(fake)
    except WriteRefused:
        return True
    return False


def test_names():
    assert project_name(P + "PilotShow_BR/") == "PilotShow_BR"
    assert project_name(P + "PilotShow_BR/PilotShow_BR.avp") == "PilotShow_BR"


def test_sandbox_allowed():
    assert check_write(Fake(P + "PilotShow_BR/"))


def test_others_refused():
    for p in ("PilotShow/", "AVIDMCP_TEST/", "OLD_TEST/", "PilotShow_BR_old/", ""):
        assert refused(Fake(P + p if p else "")), p


def test_busy_refused():
    assert refused(Fake(P + "PilotShow_BR/", busy="ModalDialog"))


def test_export_any_project():
    # output may run on real projects (the editor, 2026-11-09); writes stay sandbox-only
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


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
