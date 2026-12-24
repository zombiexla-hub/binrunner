"""Single-writer lock: a second writer (another PROCESS) is refused; a dead holder frees the lock.

Run: .venv/bin/python tests/test_writer.py
"""
import os, subprocess, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["BINRUNNER_WRITER_LOCK"] = os.path.join(tempfile.mkdtemp(), "writer.lock")

from avidmcp import writer
writer.LOCK = os.environ["BINRUNNER_WRITER_LOCK"]      # holds even when another test module imported writer first

HOLD = ("import os,sys,time; sys.path.insert(0, %r); from avidmcp import writer\n"
        "with writer.job('group_pair', 'MyShow_BR') as j:\n    j.step('grouping'); print('held', flush=True); time.sleep(30)")


def _holder():
    p = subprocess.Popen([sys.executable, "-c", HOLD % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))],
                         env=os.environ.copy(), stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def test_second_process_refused_then_freed_on_death():
    p = _holder()
    try:
        st = writer.status()
        assert st["busy"] and st["tool"] == "group_pair" and st["step"] == "grouping"
        try:
            with writer.job("version_cut", "MyShow_BR"):
                raise AssertionError("second writer got in")
        except writer.WriterBusy as e:
            assert "group_pair" in str(e)
    finally:
        p.kill(); p.wait()
    time.sleep(0.2)
    assert writer.status() == {"busy": False}          # kernel dropped the dead holder's lock
    with writer.job("version_cut", "MyShow_BR") as j:
        j.step("ok")
        assert writer.status()["busy"]
    assert writer.status() == {"busy": False}


if __name__ == "__main__":
    test_second_process_refused_then_freed_on_death()
    print("ok test_second_process_refused_then_freed_on_death")
