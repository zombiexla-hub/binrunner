"""binrunner-setup: get a fresh Mac ready.

1. Finds Media Composer and extracts its local API schema (MCAPI gRPC) from YOUR installed binary into
   ~/.binrunner/mcapi/mcapi.protoset. Nothing from Avid ships with Binrunner; the schema never leaves this Mac.
2. Writes ~/.binrunner/config.yaml if there is none (read-only defaults: no write sandbox).

    binrunner-setup [--app "/Applications/Avid Media Composer/AvidMediaComposer.app"] [--force]
"""
import argparse, mmap, os, re, sys

from google.protobuf import descriptor_pb2 as d

APP = "/Applications/Avid Media Composer/AvidMediaComposer.app"
HOME = os.path.expanduser("~/.binrunner")
NEEDLE = b"mcapi.MCAPI"

VALID = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14}
NAME_RE = re.compile(rb"\x0a([\x01-\x7f])([A-Za-z0-9_/\.\-]{1,126}\.proto)")


def varint(b, i):
    r = s = 0
    while True:
        if i >= len(b) or s > 63:
            raise ValueError
        c = b[i]; i += 1
        r |= (c & 0x7F) << s; s += 7
        if not c & 0x80:
            return r, i


def scan_len(b, start):
    """Walk wire format from start; stop at first tag that can't belong to FileDescriptorProto."""
    i, seen_name = start, False
    while i < len(b):
        try:
            tag, j = varint(b, i)
        except ValueError:
            break
        fn, wt = tag >> 3, tag & 7
        if fn not in VALID or (fn == 1 and seen_name):
            break
        if fn == 1:
            seen_name = True
        if wt == 2:
            ln, j = varint(b, j); j += ln
        elif wt == 0:
            _, j = varint(b, j)
        else:
            break
        if j > len(b):
            break
        i = j
    return i - start


def extract(path):
    b = open(path, "rb").read()
    found = {}
    for m in NAME_RE.finditer(b):
        if m.group(1)[0] != len(m.group(2)):
            continue
        start = m.start()
        n = scan_len(b, start)
        try:
            fd = d.FileDescriptorProto.FromString(b[start:start + n])
        except Exception:
            continue
        if not fd.name or (not fd.message_type and not fd.service and not fd.enum_type):
            continue
        prev = found.get(fd.name)
        if prev is None or prev.ByteSize() < fd.ByteSize():
            found[fd.name] = fd
    return found



def build_protoset(binaries, package="mcapi"):
    """FileDescriptorSet (dependencies first) of every `package.*` file found in the binaries."""
    allfd = {}
    for p in binaries:
        for k, v in extract(p).items():
            if k not in allfd or allfd[k].ByteSize() < v.ByteSize():
                allfd[k] = v
    keep = {k: v for k, v in allfd.items() if v.package.startswith(package)}
    todo = list(keep.values())
    while todo:
        for dep in todo.pop().dependency:
            if dep in allfd and dep not in keep:
                keep[dep] = allfd[dep]
                todo.append(allfd[dep])
    order, seen = [], set()

    def visit(n):
        if n in seen or n not in keep:
            return
        seen.add(n)
        for dep in keep[n].dependency:
            visit(dep)
        order.append(keep[n])
    for n in keep:
        visit(n)
    fds = d.FileDescriptorSet()
    fds.file.extend(order)
    missing = sorted({dep for v in keep.values() for dep in v.dependency if dep not in keep})
    return fds, order, missing


def find_binaries(app, min_bytes=1 << 20):
    """Mach-O files inside the app bundle that carry the MCAPI service descriptor."""
    hits = []
    for sub in ("Contents/MacOS", "Contents/Frameworks"):
        for dirpath, dirs, files in os.walk(os.path.join(app, sub)):
            dirs[:] = [x for x in dirs if x not in ("Resources", "Headers", "_CodeSignature")]
            for fn in files:
                p = os.path.join(dirpath, fn)
                try:
                    if os.path.islink(p) or os.path.getsize(p) < min_bytes:
                        continue
                    with open(p, "rb") as f:
                        if f.read(4) not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
                            continue
                        f.seek(0)
                        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                            if m.find(NEEDLE) != -1:
                                hits.append(p)
                except (OSError, ValueError):
                    continue
    return hits


CONFIG_TEMPLATE = """# Binrunner settings. Environment variables BINRUNNER_<KEY> override these.
# Projects Binrunner may WRITE bins in. Make a copy of your show project that shares its media, open the
# copy in Avid, and put its folder name here. Empty = read-only (nothing is ever written).
write_projects: []
# Never read or walk these folders. Default: every network share mounted on this Mac.
# deny: [/Volumes/OurNAS]
# Linked media on these is flagged as a crash risk. Default: network shares.
# network: [/Volumes/OurNAS]
# Where interview transcripts live (<project>/<Interview>-transcript.timing.jsonl).
transcripts: ~/Movies/Binrunner Transcripts
# whisper.cpp for the transcribe tool:
# whisper_cli: whisper-cli
# whisper_model: ~/models/ggml-large-v3-turbo.bin
# Where exports land.
# outputs: ~/Movies/Binrunner Outputs
protoset: ~/.binrunner/mcapi/mcapi.protoset
"""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="binrunner-setup", description=__doc__.split("\n")[0])
    ap.add_argument("--app", default=APP)
    ap.add_argument("--out", default=os.path.join(HOME, "mcapi"))
    ap.add_argument("--force", action="store_true", help="re-extract even if a protoset exists")
    a = ap.parse_args(argv)
    os.makedirs(HOME, exist_ok=True)
    cfg = os.path.join(HOME, "config.yaml")
    if not os.path.exists(cfg):
        open(cfg, "w").write(CONFIG_TEMPLATE)
        print(f"wrote {cfg} (read-only: no write sandbox yet)")
    else:
        print(f"kept {cfg}")
    ps = os.path.join(a.out, "mcapi.protoset")
    if os.path.exists(ps) and not a.force:
        print(f"kept {ps} (use --force to re-extract after a Media Composer update)")
        return 0
    if not os.path.isdir(a.app):
        print(f"Media Composer not found at {a.app!r}; pass --app. Bin and file tools still work without it.")
        return 1
    print(f"scanning {a.app} for the MCAPI schema ...")
    bins = find_binaries(a.app)
    if not bins:
        print("no MCAPI descriptor found in this Media Composer build (live-session tools will be unavailable)")
        return 1
    fds, order, missing = build_protoset(bins)
    methods = [m.name for fd in order for s in fd.service if s.name == "MCAPI" for m in s.method]
    if not methods:
        print("descriptors found but no mcapi.MCAPI service; nothing written")
        return 1
    os.makedirs(a.out, exist_ok=True)
    with open(ps + ".tmp", "wb") as f:
        f.write(fds.SerializeToString())
    os.replace(ps + ".tmp", ps)
    open(os.path.join(a.out, "methods.txt"), "w").write("\n".join(methods) + "\n")
    from . import compat
    rec = compat.record_source(a.out, a.app, len(methods))
    gone = compat.missing_methods(set(methods))
    print(f"wrote {ps}: {len(methods)} API methods from {len(bins)} binary(ies)" +
          (f"; missing deps {missing}" if missing else ""))
    v = rec.get("media_composer")
    if v and compat.major_minor(v) not in compat.TESTED:
        print(f"note: Media Composer {v} is not a tested version (tested: {', '.join(sorted(compat.TESTED))}); see COMPATIBILITY.md")
    for m, tools in gone.items():
        print(f"WARNING: this Media Composer has no API method {m}; affected: {'; '.join(tools)}")
    print("Next: open Media Composer, then add Binrunner to your MCP client (see README).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
