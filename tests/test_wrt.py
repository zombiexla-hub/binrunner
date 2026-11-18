"""Interrupted-save residue (.wrt) and the save-in-flight grace. No Avid, no real project.

Run: .venv/bin/python tests/test_wrt.py
"""
import os, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import project as proj


def _project():
    root = os.path.join(tempfile.mkdtemp(), "SHOW")
    os.makedirs(os.path.join(root, "01_CUTS"))
    os.makedirs(os.path.join(root, "Trash"))
    open(os.path.join(root, "SHOW.avp"), "w").close()
    return root


def _touch(p, age_s=0):
    open(p, "wb").write(b"x" * 2048)
    if age_s:
        os.utime(p, (time.time() - age_s, time.time() - age_s))


def test_stray_wrt_listing():
    root = _project()
    _touch(os.path.join(root, "01_CUTS", "CURRENT CUT.avb"))
    _touch(os.path.join(root, "01_CUTS", "CURRENT CUT.wrt"), age_s=7200)      # old residue beside a live bin
    _touch(os.path.join(root, "SOCIAL CLIPS 2.wrt"), age_s=3 * 86400)           # residue with no .avb at all
    _touch(os.path.join(root, "Trash", "OLD.wrt"), age_s=86400)
    _touch(os.path.join(root, "._SOCIAL CLIPS 2.wrt"))                         # AppleDouble noise
    rows = {r["bin"]: r for r in proj.list_stray_wrt(root)}
    assert set(rows) == {"01_CUTS/CURRENT CUT", "SOCIAL CLIPS 2"}, rows
    assert rows["01_CUTS/CURRENT CUT"]["bin_exists"] and not rows["SOCIAL CLIPS 2"]["bin_exists"]
    assert rows["01_CUTS/CURRENT CUT"]["age_h"] >= 1.9 and rows["SOCIAL CLIPS 2"]["age_h"] >= 71
    assert [r["bin"] for r in proj.list_stray_wrt(root, include_trash=True)][-1] == "Trash/OLD"


def test_saving_now_grace():
    root = _project()
    avb_p = os.path.join(root, "DAILIES.avb")
    assert not proj.saving_now(avb_p)                                           # no .wrt at all
    _touch(os.path.join(root, "DAILIES.wrt"), age_s=3600)
    assert not proj.saving_now(avb_p)                                           # stale residue: not a save
    _touch(os.path.join(root, "DAILIES.wrt"))
    assert proj.saving_now(avb_p)                                               # fresh: Avid is mid-save
    assert proj.saving_now(os.path.join(root, "DAILIES.wrt"))                   # either sibling path works
    assert not proj.saving_now(avb_p, grace_s=0)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
