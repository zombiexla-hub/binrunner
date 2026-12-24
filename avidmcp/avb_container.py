"""The .avb container, as Avid's own reader (AvidCore.framework) accepts it.

Decompiled from Media Composer 26.8 on 2026-11-17; write-up: AVB-CONTAINER-FORMAT-AvidCore.md in the NAS
docs pack. Pure stdlib. Parses ONLY the container (two magics, document header, object table), never the
objects, so it is fast and cannot be fooled by a class pyavb does not know.

Two jobs:
  check(path)              the file is Avid-shaped: 'Domain' + 'OBJD' + 'AObjDoc', DomainVersion 1..4
                           (anything else is "A future version of the Media Composer is required"), root
                           index in range, every object record accounted for, nothing after the last one.
  copy_sidecar(src, dst)   carry over the xattrs Avid keeps BESIDE the bytes: BINSTATE_RSRC (the bin's
                           view state: columns, sort, layout), com.apple.FinderInfo (type ATob, creator
                           ATve) and BIN_GUID. pyavb writes none of them and shutil.copy2 on macOS copies
                           none of them, so a pyavb-written bin opens in Avid with a default view.
"""
import ctypes, ctypes.util, filecmp, os, shutil, struct, sys, tempfile
from collections import Counter

MAGIC = b"Domain"
DOC_KEY = "OBJD"
DOC_MAGIC = "AObjDoc"
VERSIONS = (1, 2, 3, 4)          # ADomain/AObjDoc::CopyOut: (version - 5) as a byte must be >= 0xfc
AVID_XATTRS = ("BINSTATE_RSRC", "com.apple.FinderInfo", "BIN_GUID")
_COPYFILE_XATTR = 1 << 2


class _Reader:
    def __init__(self, data):
        self.d, self.pos, self.le = data, 0, True

    def take(self, n):
        if n < 0 or self.pos + n > len(self.d):
            raise EOFError(f"need {n} bytes at offset {self.pos}, file is {len(self.d)} bytes")
        b = self.d[self.pos:self.pos + n]
        self.pos += n
        return b

    def u8(self):
        return self.take(1)[0]

    def u16(self):
        return struct.unpack("<H" if self.le else ">H", self.take(2))[0]

    def i32(self):
        return struct.unpack("<i" if self.le else ">i", self.take(4))[0]

    def char4(self):
        # a 32-bit word in file byte order; Avid compares the word, so a little-endian file stores 'OBJD'
        # as the bytes 'DJBO' (AStream::ReadChar4 swaps the word, not the characters)
        return int.from_bytes(self.take(4), "little" if self.le else "big").to_bytes(4, "big").decode("latin-1")

    def string(self):
        n = self.u16()
        if n == 0xFFFF:              # Avid's null string: not the same thing as an empty one
            return None
        return self.take(n).decode("latin-1")


def read(path):
    """Parse the container. Never raises on a bad file: see out['ok'] and out['problems']."""
    out = {"path": path, "ok": False, "problems": [], "objects": 0, "class_sequence": []}
    prob = out["problems"]
    with open(path, "rb") as fh:
        data = fh.read()
    r = _Reader(data)
    try:
        n = struct.unpack("<H", r.take(2))[0]
        if n == 6:
            r.le = True
        elif n == 0x0600:
            r.le = False
        else:
            prob.append(f"Domain length field is {n:#x}, not 6 (DOMAIN_BAD_MAGIC)")
        if r.take(6) != MAGIC:
            prob.append("magic is not 'Domain' (DOMAIN_BAD_MAGIC)")
        key = r.char4()
        if key != DOC_KEY:
            prob.append(f"domain key {key!r}, Avid bins use 'OBJD' (DOMAIN_KEY_UNKNOWN)")
        dm = r.string()
        if dm != DOC_MAGIC:
            prob.append(f"document magic {dm!r}, expected 'AObjDoc' (AOBJDOC_BAD_MAGIC)")
        v = r.u8()
        out["version"] = v
        if v not in VERSIONS:
            prob.append(f"DomainVersion {v}: Avid 26.8 accepts 1..4 and writes 4 (AOBJDOC_VERSION_MISMATCH: "
                        "'A future version of the Media Composer is required to read this bin')")
        out["timestamp"] = r.string()
        num = r.i32()
        out["num_objects"] = num
        root = r.i32() if v >= 2 else num
        out["root_index"] = root
        if v >= 4:
            bo = r.char4()
            out["byte_order"] = bo
            if bo == "MMMM":
                r.le = False
            elif bo == "IIII":
                r.le = True
            else:
                prob.append(f"byteOrder {bo!r} is neither 'IIII' nor 'MMMM'")
            out["uid"] = "%08x.%08x" % (r.i32() & 0xffffffff, r.i32() & 0xffffffff)
            out["file_type"] = r.char4()
            out["file_creator"] = r.char4()
            out["creator_version"] = (r.string() or "").strip()   # 30 chars; sits where Avid skips spare01..08
            r.take(16)                                              # spare09..spare12
        else:
            out["byte_order"] = "MMMM"                              # v < 4 is always big-endian
            r.le = False
        if num < 0:
            prob.append(f"NumObjects {num} is negative")
            num = 0
        if not 1 <= root <= num:
            prob.append(f"RootObject {root} is outside 1..{num}")
        seq = out["class_sequence"]
        root_body = None
        for i in range(1, num + 1):
            cid = r.char4()
            ln = r.i32()
            if ln < 0:
                prob.append(f"object {i} ({cid}) has a negative length {ln}")
                break
            if r.pos + ln > len(data):
                prob.append(f"object {i} ({cid}) runs {r.pos + ln - len(data)} byte(s) past the end of the file")
                break
            seq.append(cid)
            if i == root:
                root_body = (r.pos, ln, r.le)
            r.pos += ln
        out["objects"] = len(seq)
        if len(seq) < num and not any("past the end" in p or "negative" in p for p in prob):
            prob.append(f"only {len(seq)} of {num} object records present")
        out["classes"] = Counter(seq).most_common()
        if 1 <= root <= len(seq):
            out["root_class"] = seq[root - 1]
            if out["root_class"] == "ABIN" and root_body:
                out.update(_abin_head(data, *root_body))
                if out.get("abin_problem"):
                    prob.append(out["abin_problem"])
            else:
                prob.append(f"the root object is {out['root_class']!r}, not a bin (ABIN)")
        if r.pos < len(data):
            out["trailing_bytes"] = len(data) - r.pos
            prob.append(f"{len(data) - r.pos} byte(s) after the last object record")
    except EOFError as e:
        prob.append(f"truncated: {e}")
    out["ok"] = not prob
    return out


def check(path):
    """read() without the per-object class list (what a tool result wants to carry)."""
    out = read(path)
    out.pop("class_sequence", None)
    return out


def compare_shape(before, after, allow_object_changes=False):
    """A pyavb write kept the container Avid-shaped and the same document identity (version, byte order,
    file type/creator, root class). With allow_object_changes=False (an unchanged round-trip) the objects
    must also be the same multiset of classes. Object ORDER is not compared: pyavb re-orders objects on
    every write and rewrites the reference indexes to match, which Avid accepts (observed 2026-11-17:
    103 of 583 positions kept on a plain re-save). Bodies may always differ."""
    a, b = read(before), read(after)
    diffs = []
    if not a["ok"]:
        diffs.append("before: " + "; ".join(a["problems"]))
    if not b["ok"]:
        diffs.append("after: " + "; ".join(b["problems"]))
    for k in ("version", "byte_order", "file_type", "file_creator", "root_class"):
        if a.get(k) != b.get(k):
            diffs.append(f"{k}: {a.get(k)!r} -> {b.get(k)!r}")
    ca, cb = Counter(a["class_sequence"]), Counter(b["class_sequence"])
    if not allow_object_changes and ca != cb:
        delta = {c: cb.get(c, 0) - ca.get(c, 0) for c in set(ca) | set(cb) if ca.get(c, 0) != cb.get(c, 0)}
        diffs.append(f"object classes changed: {delta} (after - before)")
    same = sum(1 for x, y in zip(a["class_sequence"], b["class_sequence"]) if x == y)
    return {"ok": not diffs, "differences": diffs,
            "reordered": len(a["class_sequence"]) - same,
            "before": {k: a.get(k) for k in ("version", "num_objects", "root_class")},
            "after": {k: b.get(k) for k in ("version", "num_objects", "root_class")}}


# ------------------------------------------------------------------ the sidecar Avid keeps in xattrs
_lib = None


def _libc():
    global _lib
    if _lib is None:
        _lib = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        _lib.listxattr.restype = ctypes.c_ssize_t
        _lib.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        _lib.getxattr.restype = ctypes.c_ssize_t
        _lib.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.c_uint32, ctypes.c_int]
        _lib.setxattr.restype = ctypes.c_int
        _lib.setxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.c_uint32, ctypes.c_int]
        _lib.copyfile.restype = ctypes.c_int
        _lib.copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
    return _lib


def _getxattr(path, name):
    lib = _libc()
    p, n = os.fsencode(path), name.encode()
    sz = lib.getxattr(p, n, None, 0, 0, 0)
    if sz <= 0:
        return b""
    buf = ctypes.create_string_buffer(sz)
    got = lib.getxattr(p, n, buf, sz, 0, 0)
    return buf.raw[:max(got, 0)]


def sidecar(path):
    """{name: byte length} for the Avid xattrs present on `path` ({} off macOS or when none are set)."""
    if sys.platform != "darwin":
        return {}
    lib = _libc()
    p = os.fsencode(path)
    n = lib.listxattr(p, None, 0, 0)
    if n <= 0:
        return {}
    buf = ctypes.create_string_buffer(n)
    n = lib.listxattr(p, buf, n, 0)
    names = [x.decode("utf-8", "replace") for x in buf.raw[:max(n, 0)].split(b"\0") if x]
    return {nm: len(_getxattr(path, nm)) for nm in names if nm in AVID_XATTRS}


def finder_type(path):
    """('ATob', 'ATve') from com.apple.FinderInfo, or None."""
    if sys.platform != "darwin":
        return None
    fi = _getxattr(path, "com.apple.FinderInfo")
    if len(fi) < 8 or fi[:8] == b"\0" * 8:
        return None
    return fi[:4].decode("latin-1"), fi[4:8].decode("latin-1")


def copy_sidecar(src, dst):
    """Copy every xattr of `src` onto `dst` (copyfile(3) with COPYFILE_XATTR; data untouched).
    Returns sidecar(dst). Use it on any file pyavb wrote before it replaces or sits beside an Avid bin."""
    if sys.platform != "darwin":
        return {}
    rc = _libc().copyfile(os.fsencode(src), os.fsencode(dst), None, _COPYFILE_XATTR)
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"copyfile(COPYFILE_XATTR) {src} -> {dst}: {os.strerror(err)}")
    return sidecar(dst)


# ------------------------------------------------------------------ the ABin head (root object), 2026-11-17 RE pass 2
# Body layout as pyavb's Bin.read and the decompile agree: tag 0x02, bin version byte (0x0e = classic,
# 0x0f = "large bin": item count widened to u32; Avid switches to it at 0x7fff = 32,767 objects and
# MC/Symphony < 6.5.1 cannot open it), view-setting ref (u32), bin UID (u64), item count (u16 | u32).
LARGE_BIN_OBJECTS = 0x7fff


def _abin_head(data, pos, ln, le):
    end = "<" if le else ">"
    data, pos = data[pos:pos + ln], 0                # never read past this object into the next one
    try:
        if data[pos] != 0x02:
            return {"abin_problem": f"ABIN body starts with {data[pos]:#04x}, expected tag 0x02"}
        ver = data[pos + 1]
        uid = struct.unpack(end + "Q", data[pos + 6:pos + 14])[0]
        if ver == 0x0f:
            items = struct.unpack(end + "I", data[pos + 14:pos + 18])[0]
        else:
            items = struct.unpack(end + "H", data[pos + 14:pos + 16])[0]
        return {"bin_version": ver, "large_bin": ver == 0x0f, "bin_uid": f"{uid:016x}", "bin_items": items}
    except (IndexError, struct.error) as e:
        return {"abin_problem": f"ABIN head unreadable: {e}"}


def bin_uid(path):
    """The ABin UID Avid uses to refuse a second open ('A copy named ... is already open'), or None."""
    return read(path).get("bin_uid")


def uid_clashes(paths):
    """{uid: [paths]} for every bin UID carried by more than one .avb. Avid identifies open bins by this UID,
    not by path (CheckBinCB, decompiled 2026-11-17): with one of them open, the other refuses to open."""
    seen = {}
    for p in paths:
        u = bin_uid(p)
        if u:
            seen.setdefault(u, []).append(p)
    return {u: ps for u, ps in seen.items() if len(ps) > 1}


def copy_type_only(dst):
    """Give a NEW pyavb-written bin Avid's Finder type (ATob/ATve) and nothing else. Never copy another bin's
    BINSTATE_RSRC or BIN_GUID onto a different bin: the state blob carries that bin's UID (AProject::GetBinUID
    reads it from there), which would make Avid treat the two as copies of one bin."""
    if sys.platform != "darwin":
        return None
    fi = bytearray(32)
    fi[0:8] = b"ATobATve"
    rc = _libc().setxattr(os.fsencode(dst), b"com.apple.FinderInfo", bytes(fi), 32, 0, 0)
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"setxattr FinderInfo {dst}: {os.strerror(err)}")
    return finder_type(dst)


def put_file(new, dst, sidecar_from=None, overwrite=False):
    """Put `new` at `dst` in one step: a full copy is made beside `dst` first, so a crash or a full disk leaves either
    the old file or the new one, never half of one. overwrite=False never replaces a file that appeared meanwhile.
    sidecar_from: copy Avid's xattrs from this bin; None gives the new bin Avid's Finder type only."""
    folder = os.path.dirname(dst)
    fd, tmp = tempfile.mkstemp(prefix=".br-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as out, open(new, "rb") as src:
            shutil.copyfileobj(src, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        if os.path.exists(dst):
            shutil.copymode(dst, tmp)
        else:
            os.chmod(tmp, 0o644)
        copy_sidecar(sidecar_from, tmp) if sidecar_from else copy_type_only(tmp)
        if not filecmp.cmp(new, tmp, shallow=False):
            raise OSError(f"the copy of {os.path.basename(dst)} does not match; nothing was replaced")
        if overwrite:
            os.replace(tmp, dst)
        else:
            try:
                os.link(tmp, dst)                # fails when dst exists, with no gap between looking and writing
            except FileExistsError:
                raise
            except OSError:                      # a disk without hard links
                if os.path.lexists(dst):
                    raise FileExistsError(dst)
                os.rename(tmp, dst)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def refuse_target(project_root, path):
    """Why Binrunner must not write `path` as a bin in this project, or None. From the open-path decompile:
    Avid refuses bins in the Attic or the project Trash, and refuses a second bin with an open bin's UID."""
    # resolve links first: a link inside the project can lead anywhere
    path = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))), os.path.basename(path))
    project_root = os.path.realpath(project_root)
    if os.path.islink(path):
        return f"{path} is a link, not a bin file"
    rel = os.path.relpath(path, project_root)
    parts = rel.split(os.sep)
    if rel.startswith(".."):
        return f"{path} is outside the project folder"
    if "Trash" in parts[:-1]:
        return "target is inside the project Trash (Avid will not open bins from there)"
    if "Avid Attic" in os.path.abspath(path):
        return "target is inside the Avid Attic (Avid will not open bins from there)"
    lock = path[:-4] + ".lck"
    if os.path.exists(lock):
        return f"the bin is locked ({os.path.basename(lock)}): someone has it open"
    if os.path.exists(path):
        u = bin_uid(path)
        if u:
            for dp, ds, fs in os.walk(project_root):
                if dp == project_root and "Trash" in ds:
                    ds.remove("Trash")           # Avid never opens a bin from there, so a twin there is no clash
                for fn in fs:
                    q = os.path.join(dp, fn)
                    if fn.endswith(".avb") and not fn.startswith("._") and os.path.abspath(q) != os.path.abspath(path) \
                            and bin_uid(q) == u:
                        return f"bin UID {u} is also carried by {os.path.relpath(q, project_root)}: Avid would refuse one of them"
    return None
