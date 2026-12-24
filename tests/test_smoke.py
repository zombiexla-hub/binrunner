"""Smoke tests that need no Avid and no real project.

Run: .venv/bin/python tests/test_smoke.py
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import paths, mediaindex, bible, tools


def test_nas_denied():
    try:
        paths.check_read("/Volumes/NAS/anything.avb")
    except paths.PathRefused:
        return
    raise AssertionError("NAS path was not refused")


def test_umid_key():
    k = mediaindex.umid_key("urn:smpte:umid:060a2b34.01010105.01010f10.13000000."
                            "7f76641f.13159906.df94d011.e5e02f12")
    assert k == "7f76641f13159906df94d011e5e02f12"


def test_umid_regex_finds_package_id():
    umid = bytes.fromhex("060a2b340101010501010f10130000007f76641f13159906df94d011e5e02f12")
    blob = b"\x00" * 100 + umid + b"\xff" * 50
    found = [m.group(0)[-16:].hex() for m in mediaindex.UMID_RE.finditer(blob)]
    assert found == ["7f76641f13159906df94d011e5e02f12"]


def test_bible_validate():
    ok = {"show": {"name": "X"}, "naming": {"sequence": "^A_\\d+"},
          "cast": [{"name": "A B", "code": "A", "release": "RELEASED"}]}
    assert bible.validate(ok) == []
    assert bible.validate({"show": {"name": "X"}, "naming": {"sequence": "("}})  # bad regex
    assert bible.validate({"nope": 1})
    assert bible.validate({"show": {"name": "X"}, "cast": [{"name": "a", "code": "A"}, {"name": "b", "code": "A"}]})
    assert bible.validate({"show": {"name": "X"}, "cast": [{"name": "a", "code": "A", "release": "MAYBE"}]})


def test_bible_merge():
    house = {"bins": {"never_touch": ["CURRENT CUT"], "binrunner_prefix": "BR "}, "naming": {"tape": "x"}}
    show = {"bins": {"never_touch": ["CURRENT CUT", "OLD CUTS"]}, "naming": {"sequence": "y"}}
    m = bible._merge(house, show)
    assert m["bins"] == {"never_touch": ["CURRENT CUT", "OLD CUTS"], "binrunner_prefix": "BR "}
    assert m["naming"] == {"tape": "x", "sequence": "y"}


def test_examples_validate():
    import yaml
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "avidmcp", "examples")
    assert bible.validate(yaml.safe_load(open(os.path.join(root, "_house.example.yaml"))), is_project=False) == []
    assert bible.validate(yaml.safe_load(open(os.path.join(root, "show.example.yaml")))) == []


def test_diff():
    a = [{"mob_id": "1", "name": "A", "kind": "clip", "modified": "t1", "length": 5, "color": ""}]
    b = [{"mob_id": "1", "name": "A2", "kind": "clip", "modified": "t2", "length": 5, "color": ""},
         {"mob_id": "2", "name": "B", "kind": "sequence", "modified": "t", "length": 1, "color": ""}]
    d = tools._diff(a, b)
    assert d["added"] == [{"name": "B", "kind": "sequence"}] and not d["removed"]
    assert d["changed"][0]["fields"] == ["name", "modified"]


def test_lint_on_local_project_if_present():
    """Opt-in (BINRUNNER_TEST_LOCAL_PROJECT=<project>): the default run never walks ~/Documents/Avid Projects."""
    name = os.environ.get("BINRUNNER_TEST_LOCAL_PROJECT")
    if not name:
        return
    from avidmcp import project, bible as bm
    names = [p["name"] for p in project.list_projects()]
    if name not in names or bm.load(name) is None:
        return  # not on this machine
    from avidmcp.lint import lint_project
    r = lint_project(name)
    rules = {f["rule"] for f in r["findings"]}
    assert {"current_cut_crowded", "sequence_junk_suffix", "missing_source_mob"} <= rules, rules


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
