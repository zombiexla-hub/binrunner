"""Index Avid-managed MXF media by package UMID, so a bin's managed clips can
be checked online/offline WITHOUT Avid (Avid's own msmMMOB.mdb is undocumented).

Avid OP-Atom MXF names don't carry the mob id, so we read each file's header
(first 256 KB) and collect every SMPTE UMID in it. A managed clip's media is
present when its file-mob UMID shows up in some MXF on a mounted volume.
Cached by (size, mtime) in the store: re-scans only new or changed files.
"""
import glob, os, re

from .paths import is_denied
from . import store

HEAD = 256 * 1024
# 32-byte UMID: 06 0a 2b 34 01 01 01 0x 01 01 0f xx  + 20 more bytes
UMID_RE = re.compile(rb"\x06\x0a\x2b\x34\x01\x01\x01[\x01-\x0f]\x01\x01\x0f.{21}", re.S)


def umid_key(s):
    """'urn:smpte:umid:060a2b34.01010105.01010f10.13000000.7f76641f....' -> material hex (last 16 bytes)."""
    h = s.split("umid:")[-1].replace(".", "").lower()
    return h[-32:]


def mxf_roots():
    roots = []
    for vol in glob.glob("/Volumes/*"):
        if is_denied(vol):
            continue
        for sub in ("Avid MediaFiles/MXF", "OMFI MediaFiles"):
            p = os.path.join(vol, sub)
            if os.path.isdir(p):
                roots.append(p)
    return roots


def build(con=None, roots=None):
    con = con or store.connect()
    roots = roots if roots is not None else mxf_roots()
    known = {r[0]: (r[1], r[2]) for r in con.execute("SELECT path,size,mtime FROM mxf_index")}
    seen, scanned = set(), 0
    for root in roots:
        for dirpath, _, files in os.walk(root):
            for fn in files:
                if fn.startswith("._") or not fn.lower().endswith((".mxf", ".omf", ".omfi")):
                    continue
                p = os.path.join(dirpath, fn)
                seen.add(p)
                try:
                    stt = os.stat(p)
                except OSError:
                    continue
                if known.get(p) == (stt.st_size, stt.st_mtime):
                    continue
                with open(p, "rb") as f:
                    head = f.read(HEAD)
                ids = sorted({m.group(0)[-16:].hex() for m in UMID_RE.finditer(head)})
                con.execute("INSERT OR REPLACE INTO mxf_index(path,size,mtime,umids) VALUES(?,?,?,?)",
                            (p, stt.st_size, stt.st_mtime, " ".join(ids)))
                scanned += 1
    # forget files under the scanned roots that are gone
    for p in known:
        if any(p.startswith(r) for r in roots) and p not in seen:
            con.execute("DELETE FROM mxf_index WHERE path=?", (p,))
    con.commit()
    return {"roots": roots, "files": len(seen), "scanned": scanned}


def lookup(con=None):
    """material-hex -> path for every indexed MXF."""
    con = con or store.connect()
    out = {}
    for path, umids in con.execute("SELECT path, umids FROM mxf_index"):
        for u in (umids or "").split():
            out.setdefault(u, path)
    return out


def lookup_all(con=None):
    """material-hex -> EVERY indexed MXF that carries it. A clip's picture and each of its audio tracks are separate
    files that name the same master, so `lookup` (first path wins) can hand back an audio file for a video clip."""
    con = con or store.connect()
    out = {}
    for path, umids in con.execute("SELECT path, umids FROM mxf_index"):
        for u in (umids or "").split():
            out.setdefault(u, []).append(path)
    return out
