"""compat: installed Media Composer vs tested versions, and the API methods Binrunner calls (no Avid needed)."""
import glob, json, os, plistlib, re, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import compat as C


def _app(tmp_path, version):
    app = tmp_path / "Fake.app"
    (app / "Contents").mkdir(parents=True, exist_ok=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleShortVersionString": version}, f)
    return str(app)


def _schema(tmp_path, monkeypatch, methods=None, source=None):
    from google.protobuf import descriptor_pb2 as d
    dd = tmp_path / "mcapi"; dd.mkdir(exist_ok=True)
    fds = d.FileDescriptorSet()
    fd = fds.file.add(); fd.name = "MCAPI.proto"; fd.package = "mcapi"
    sv = fd.service.add(); sv.name = "MCAPI"
    for m in methods or []:
        sv.method.add().name = m
    (dd / "mcapi.protoset").write_bytes(fds.SerializeToString() if methods is not None else b"\xff\xff not a schema")
    monkeypatch.setenv("BINRUNNER_PROTOSET", str(dd / "mcapi.protoset"))
    if source is not None:
        (dd / "source.json").write_text(json.dumps(source))
    return str(dd)


def _all():
    return sorted({m for _, ms in C.USES.values() for m in ms})


def test_uses_table_matches_the_source():
    """Every API method the code calls is in USES under its module, and nothing in USES is stale."""
    pkg = os.path.dirname(C.__file__)
    found = {}
    for p in glob.glob(os.path.join(pkg, "*.py")):
        mod = os.path.basename(p)[:-3]
        if mod in ("mcapi", "compat", "setup_mac"):
            continue
        ms = set(re.findall(r'\.(?:call|stream|change)\(\s*"([A-Z][A-Za-z]+)"', open(p).read()))
        if ms:
            found[mod] = ms
    assert {k: set(v[1]) for k, v in C.USES.items()} == found


def test_tested_version_with_a_matching_schema_is_quiet(tmp_path, monkeypatch):
    app = _app(tmp_path, "26.8.0.58987")
    _schema(tmp_path, monkeypatch, _all(), {"media_composer": "26.8.0.58987"})
    r = C.check(app)
    assert r["tested"] and r["api_missing"] == {} and r["notes"] == [] and r["api_schema_from"] == "26.8.0.58987"


def test_untested_version_stale_schema_and_a_missing_method_all_speak(tmp_path, monkeypatch):
    app = _app(tmp_path, "27.2.0.1")
    _schema(tmp_path, monkeypatch, [m for m in _all() if m != "CreateSubClip"], {"media_composer": "26.8.0.58987"})
    r = C.check(app)
    assert not r["tested"] and r["api_missing"] == {"CreateSubClip": ["group_angles, link_media", "group_pair", "pull"]}
    text = " ".join(r["notes"])
    assert "not a tested version" in text and "binrunner-setup --force" in text and "api_missing" in text


def test_no_avid_and_no_recorded_source(tmp_path, monkeypatch):
    _schema(tmp_path, monkeypatch, _all())
    r = C.check(str(tmp_path / "nothing.app"))
    assert r["media_composer"] is None and not r["tested"] and "not found" in r["notes"][0]
    r = C.check(_app(tmp_path, "26.8.1"))
    assert r["tested"] and r["api_missing"] == {} and any("no recorded source version" in n for n in r["notes"])
    _schema(tmp_path, monkeypatch, None)                                   # a schema file that is not a schema
    r = C.check(_app(tmp_path, "26.8.1"))
    assert r["api_missing"] is None and any("cannot be read" in n for n in r["notes"])


def test_setup_records_where_the_schema_came_from(tmp_path):
    app = _app(tmp_path, "26.8.0.58987")
    out = tmp_path / "out"; out.mkdir()
    rec = C.record_source(str(out), app, 70)
    assert rec == json.load(open(out / "source.json")) and rec["media_composer"] == "26.8.0.58987" and rec["methods"] == 70
    assert C.missing_methods(set(_all())) == {} and "ExportFile" in C.missing_methods(set())
