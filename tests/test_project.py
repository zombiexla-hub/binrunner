"""Bin lookup by short name. No Avid, no real project.

Run: .venv/bin/python -m pytest tests/test_project.py
"""
import os, sys, tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import bible, project as proj

OWN_IV = "02_VIDEO/03_SHOW - INTERVIEWS"
OWN_MX = "04_AUDIO/05_SHOW - MUSIC"
SUPPORT_IV = "01_CUTS/CUT SOURCES/CUT SOURCES - INTERVIEWS"
SUPPORT_MX = "01_CUTS/CUT SOURCES/CUT SOURCES - MUSIC"


def _project(bins):
    root = os.path.join(tempfile.mkdtemp(), "SHOW")
    os.makedirs(root)
    open(os.path.join(root, "SHOW.avp"), "w").close()
    for b in bins:
        p = os.path.join(root, b + ".avb")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(b"x")
    return root


def _bible(monkeypatch, required=None, name="SHOW", text=None):
    d = tempfile.mkdtemp()
    monkeypatch.setattr(bible, "BIBLE_DIR", d)
    if text is None and required is None:
        return d
    if text is None:
        text = "show: {name: Show}\nbins:\n  required:\n" + "".join(f"    - {r}\n" for r in required)
    open(os.path.join(d, f"{name}.yaml"), "w").write(text)
    return d


def _rel(root, path):
    return os.path.relpath(path, root)[:-4]


def test_short_name_prefers_the_bible_bin(monkeypatch):
    root = _project([OWN_IV, OWN_MX, SUPPORT_IV, SUPPORT_MX])
    _bible(monkeypatch, required=[OWN_IV, OWN_MX])
    assert _rel(root, proj.resolve_bin(root, "INTERVIEWS")) == OWN_IV
    assert _rel(root, proj.resolve_bin(root, "MUSIC")) == OWN_MX
    assert _rel(root, proj.resolve_bin(root, "music.avb")) == OWN_MX


def test_support_bin_still_reachable_by_its_own_name(monkeypatch):
    root = _project([OWN_IV, SUPPORT_IV])
    _bible(monkeypatch, required=[OWN_IV])
    assert _rel(root, proj.resolve_bin(root, "CUT SOURCES - INTERVIEWS")) == SUPPORT_IV
    assert _rel(root, proj.resolve_bin(root, SUPPORT_IV)) == SUPPORT_IV


def test_no_bible_stays_ambiguous(monkeypatch):
    root = _project([OWN_IV, SUPPORT_IV])
    _bible(monkeypatch)                                   # empty bible folder
    with pytest.raises(LookupError):
        proj.resolve_bin(root, "INTERVIEWS")


def test_bible_naming_neither_or_both_stays_ambiguous(monkeypatch):
    root = _project([OWN_IV, SUPPORT_IV])
    _bible(monkeypatch, required=["02_VIDEO/01_SHOW - DAILIES"])
    with pytest.raises(LookupError):
        proj.resolve_bin(root, "INTERVIEWS")
    _bible(monkeypatch, required=[OWN_IV, SUPPORT_IV])
    with pytest.raises(LookupError):
        proj.resolve_bin(root, "INTERVIEWS")


def test_broken_bible_stays_ambiguous(monkeypatch):
    root = _project([OWN_IV, SUPPORT_IV])
    _bible(monkeypatch, text="bins: {required: [x]}\n")    # no show.name: the bible does not validate
    with pytest.raises(LookupError):
        proj.resolve_bin(root, "INTERVIEWS")


def test_duplicate_bible_inherits_the_show_tree(monkeypatch):
    root = _project([OWN_IV, SUPPORT_IV])                 # project folder is SHOW; its bible extends BASE
    d = _bible(monkeypatch, required=[OWN_IV], name="BASE")
    open(os.path.join(d, "SHOW.yaml"), "w").write("extends: BASE\nshow: {name: Show duplicate}\n")
    assert _rel(root, proj.resolve_bin(root, "INTERVIEWS")) == OWN_IV


def test_unambiguous_lookup_never_needs_a_bible(monkeypatch):
    root = _project([OWN_IV, OWN_MX])
    monkeypatch.setattr(proj, "_bible_bins", lambda project: (_ for _ in ()).throw(AssertionError("bible read")))
    assert _rel(root, proj.resolve_bin(root, "INTERVIEWS")) == OWN_IV
    with pytest.raises(FileNotFoundError):
        proj.resolve_bin(root, "NO SUCH BIN")
