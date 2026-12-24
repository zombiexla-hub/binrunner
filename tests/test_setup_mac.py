"""binrunner-setup: find the MCAPI descriptor in an app bundle and write a protoset (synthetic binary)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from google.protobuf import descriptor_pb2 as d
from avidmcp import setup_mac as S


def _fake_app():
    fd = d.FileDescriptorProto(name="mcapi/mcapi.proto", package="mcapi")
    fd.message_type.add(name="Req")
    fd.message_type.add(name="Resp")
    svc = fd.service.add(name="MCAPI")
    svc.method.add(name="GetAppInfo", input_type=".mcapi.Req", output_type=".mcapi.Resp")
    blob = b"\xcf\xfa\xed\xfe" + b"\0" * (1 << 20) + b"/mcapi.MCAPI/GetAppInfo\0" + fd.SerializeToString() + b"\0" * 64
    app = os.path.join(tempfile.mkdtemp(), "Fake.app")
    os.makedirs(os.path.join(app, "Contents/MacOS"))
    open(os.path.join(app, "Contents/MacOS/Fake"), "wb").write(blob)
    open(os.path.join(app, "Contents/MacOS/small"), "wb").write(b"\xcf\xfa\xed\xfe mcapi.MCAPI")  # too small
    return app


def test_setup_writes_protoset_and_config(monkeypatch):
    home = tempfile.mkdtemp()
    monkeypatch.setattr(S.config, "CONFIG", os.path.join(home, "config.yaml"))
    app = _fake_app()
    assert [os.path.basename(p) for p in S.find_binaries(app)] == ["Fake"]
    out = os.path.join(home, "mcapi")
    assert S.main(["--app", app, "--out", out]) == 0
    assert open(os.path.join(out, "methods.txt")).read().split() == ["GetAppInfo"]
    assert "write_projects: []" in open(os.path.join(home, "config.yaml")).read()
    from avidmcp.mcapi import MCAPI
    assert MCAPI(protoset=os.path.join(out, "mcapi.protoset")).methods() == ["GetAppInfo"]
    assert S.main(["--app", app, "--out", out]) == 0          # second run keeps the protoset
    cfg = open(os.path.join(home, "config.yaml")).read()
    assert cfg.count("\navid_app:") == 1 and cfg.count("\nprotoset:") == 1 and out in cfg       # both choices are remembered
    assert "# your initials" in cfg.lower() and os.path.exists(os.path.join(home, "examples", "show.example.yaml"))


def test_an_incomplete_schema_is_not_installed(monkeypatch):
    home = tempfile.mkdtemp()
    monkeypatch.setattr(S.config, "CONFIG", os.path.join(home, "config.yaml"))
    real = S.build_protoset
    monkeypatch.setattr(S, "build_protoset", lambda b: (*real(b)[:2], ["google/protobuf/any.proto"]))
    assert S.main(["--app", _fake_app(), "--out", os.path.join(home, "m")]) == 1
    assert not os.path.exists(os.path.join(home, "m", "mcapi.protoset"))


def test_scan_survives_bytes_that_are_not_a_schema():
    assert S.scan_len(b"\x0a\x02ab" + b"\x12" + b"\xff" * 80, 0) == 4


def test_missing_app_is_not_fatal(monkeypatch):
    monkeypatch.setattr(S.config, "CONFIG", os.path.join(tempfile.mkdtemp(), "config.yaml"))
    assert S.main(["--app", "/nonexistent/Avid.app", "--out", tempfile.mkdtemp()]) == 1
