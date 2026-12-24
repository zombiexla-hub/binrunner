"""Container checker + xattr sidecar. Synthetic bins are built from the decompiled AvidCore spec; the
real-bin checks skip when the duplicate project is not on this machine.

Run: .venv/bin/python tests/test_avb_container.py
"""
import os, struct, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import avb_container as C

# Opt-in: point BINRUNNER_TEST_REAL_BIN at a bin Media Composer saved (never probed by default: the tests must not
# reach into ~/Documents/Avid Projects, where macOS privacy prompts can hang an unattended run).
REAL = os.environ.get("BINRUNNER_TEST_REAL_BIN", "/nonexistent/real.avb")


def _c4(s, le):
    return int.from_bytes(s.encode(), "big").to_bytes(4, "little" if le else "big")


def _s(s, le):
    b = s.encode()
    return struct.pack("<H" if le else ">H", len(b)) + b


def _i(n, le):
    return struct.pack("<i" if le else ">i", n)


def build(version=4, le=True, objects=(("ATTR", b"\x01\x02\x03"), ("ABIN", b"\x02\x0e" + b"\x00" * 14)), root=None, trailing=b""):
    # the Domain length field is a uint16 in FILE order: 06 00 for little-endian, 00 06 for big-endian
    h = struct.pack("<H" if le else ">H", 6) + b"Domain" + _c4("OBJD", le) + _s("AObjDoc", le)
    h += bytes([version]) + _s("2026/11/17 01:00:00", le)
    n = len(objects)
    h += _i(n, le)
    if version >= 2:
        h += _i(n if root is None else root, le)
    if version >= 4:
        h += _c4("IIII" if le else "MMMM", le) + _i(0x1234, le) + _i(0x5678, le) + _c4("ATob", le) + _c4("ATve", le)
        h += _s("pyavb test".ljust(30), le) + b"\0" * 16
    return h + b"".join(_c4(c, le) + _i(len(b), le) + b for c, b in objects) + trailing


def _tmp(data):
    fd, p = tempfile.mkstemp(suffix=".avb")
    os.write(fd, data); os.close(fd)
    return p


def test_little_endian_v4():
    r = C.check(_tmp(build()))
    assert r["ok"], r["problems"]
    assert (r["version"], r["byte_order"], r["file_type"], r["file_creator"]) == (4, "IIII", "ATob", "ATve")
    assert r["num_objects"] == 2 and r["root_index"] == 2 and r["root_class"] == "ABIN"
    assert r["classes"] == [("ATTR", 1), ("ABIN", 1)] and r["creator_version"] == "pyavb test"


def test_big_endian_v4_and_v2():
    r = C.check(_tmp(build(le=False)))
    assert r["ok"] and r["byte_order"] == "MMMM" and r["root_class"] == "ABIN", r["problems"]
    r = C.check(_tmp(build(version=2, le=False)))      # pre-v4 files have no byteOrder field and are big-endian
    assert r["ok"] and r["version"] == 2 and r["byte_order"] == "MMMM", r["problems"]


def test_future_version_is_refused():
    r = C.check(_tmp(build(version=5)))
    assert not r["ok"] and any("future version" in p for p in r["problems"]), r["problems"]


def test_bad_root_trailing_and_truncation():
    assert any("RootObject" in p for p in C.check(_tmp(build(root=3)))["problems"])
    assert any("after the last object" in p for p in C.check(_tmp(build(trailing=b"xx")))["problems"])
    r = C.check(_tmp(build()[:-3]))
    assert not r["ok"] and any("past the end" in p or "truncated" in p for p in r["problems"]), r["problems"]


def test_shape_compare():
    a = _tmp(build())
    b = _tmp(build(objects=(("ATTR", b"\x01\x02\x03\x04\x05"), ("ABIN", b"\x02\x0e" + b"\x00" * 14))))     # bodies may change
    assert C.compare_shape(a, b)["ok"]
    c = _tmp(build(objects=(("ABIN", b"\x02\x0e" + b"\x00" * 14), ("ATTR", b"\x01")), root=1))          # order may change too
    d = C.compare_shape(a, c)
    assert d["ok"] and d["reordered"] == 2, d
    e = _tmp(build(objects=(("ABIN", b"\x02\x0e" + b"\x00" * 14),)))                                       # dropping one may not
    d = C.compare_shape(a, e)
    assert not d["ok"] and any("classes changed" in x for x in d["differences"]), d
    assert C.compare_shape(a, e, allow_object_changes=True)["ok"]                         # unless it is an edit


def test_sidecar_copy():
    if sys.platform != "darwin":
        return
    a, b = _tmp(build()), _tmp(build())
    subprocess.run(["/usr/bin/xattr", "-w", "BINSTATE_RSRC", "view-state-bytes", a], check=True)
    subprocess.run(["/usr/bin/xattr", "-wx", "com.apple.FinderInfo", (b"ATobATve" + b"\0" * 24).hex(), a], check=True)
    assert C.sidecar(b) == {}
    got = C.copy_sidecar(a, b)
    assert got == {"BINSTATE_RSRC": 16, "com.apple.FinderInfo": 32}, got
    assert C.finder_type(b) == ("ATob", "ATve")
    assert open(b, "rb").read() == build()           # data untouched


def test_real_avid_bin_if_present():
    if not os.path.exists(REAL):
        return
    r = C.check(REAL)
    assert r["ok"], r["problems"]
    assert r["version"] == 4 and r["byte_order"] == "IIII" and (r["file_type"], r["file_creator"]) == ("ATob", "ATve")
    assert r["root_class"] == "ABIN" and r["creator_version"].startswith("Media Composer")
    assert r["root_index"] == r["num_objects"]       # Avid writes the root last


def test_pyavb_roundtrip_keeps_shape_if_present():
    if not os.path.exists(REAL):
        return
    import avb
    out = _tmp(b"")
    with avb.open(REAL) as f:
        f.write(out)
    d = C.compare_shape(REAL, out)
    assert d["ok"], d["differences"]


def _abin(uid, items=3, large=False, le=True):
    e = "<" if le else ">"
    return b"\x02" + bytes([0x0f if large else 0x0e]) + struct.pack(e + "I", 0) + struct.pack(e + "Q", uid) + \
        (struct.pack(e + "I", items) if large else struct.pack(e + "H", items))


def test_abin_head():
    r = C.check(_tmp(build(objects=(("ATTR", b"\x01"), ("ABIN", _abin(0xABCDEF0123456789, 7))))))
    assert r["ok"] and r["bin_uid"] == "abcdef0123456789" and r["bin_items"] == 7 and not r["large_bin"], r
    r = C.check(_tmp(build(le=False, objects=(("ABIN", _abin(5, 40000, large=True, le=False)),))))
    assert r["ok"] and r["bin_uid"] == "0000000000000005" and r["bin_items"] == 40000 and r["large_bin"], r


def test_uid_clash_and_refuse_target():
    proj = tempfile.mkdtemp()
    os.makedirs(os.path.join(proj, "Trash"))
    one = os.path.join(proj, "A.avb"); two = os.path.join(proj, "A copy.avb"); three = os.path.join(proj, "B.avb")
    for p, u in ((one, 1), (two, 1), (three, 2)):
        open(p, "wb").write(build(objects=(("ABIN", _abin(u)),)))
    clashes = C.uid_clashes([one, two, three])
    assert list(clashes) == ["0000000000000001"] and sorted(clashes["0000000000000001"]) == sorted([one, two])
    assert "also carried by" in C.refuse_target(proj, two)
    assert C.refuse_target(proj, three) is None
    assert "Trash" in C.refuse_target(proj, os.path.join(proj, "Trash", "X.avb"))
    assert "outside" in C.refuse_target(proj, "/tmp/elsewhere.avb")


def test_type_only_for_new_bins():
    if sys.platform != "darwin":
        return
    p = _tmp(build())
    assert C.copy_type_only(p) == ("ATob", "ATve")
    assert "BINSTATE_RSRC" not in C.sidecar(p)


def test_pyavb_roundtrip_keeps_null_strings_if_present():
    """AvidCore: a 0xFFFF string is NULL, not empty. pyavb reads both as "" — check its writer still puts the
    same null/empty/value mix back (true on the pilot show bins 2026-11-17; guards a pyavb upgrade)."""
    if not os.path.exists(REAL):
        return
    import collections, avb
    from avb import ioctx
    seen = collections.Counter(); orig = ioctx.AVBIOContext.read_string

    def probe(self, f, encoding="macroman"):
        pos = f.tell(); n = self.read_u16(f); f.seek(pos)
        seen["null" if n == 0xFFFF else "empty" if n == 0 else "value"] += 1
        return orig(self, f, encoding)

    def count(p):
        seen.clear()
        with avb.open(p) as f:
            for i in f.content.items:
                _ = i.mob
        return dict(seen)

    ioctx.AVBIOContext.read_string = probe
    try:
        out = _tmp(b"")
        with avb.open(REAL) as f:
            for i in f.content.items:
                _ = i.mob
            f.write(out)
        a, b = count(REAL), count(out)
        assert a == b, (a, b)
    finally:
        ioctx.AVBIOContext.read_string = orig


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
