"""binrunner-setup: get a fresh Mac ready.

1. Finds Media Composer and extracts its local API schema (MCAPI gRPC) from YOUR installed binary into
   ~/.binrunner/mcapi/mcapi.protoset. Nothing from Avid ships with Binrunner; the schema never leaves this Mac.
2. Writes ~/.binrunner/config.yaml if there is none (read-only defaults).

    binrunner-setup [--app "/Applications/Avid Media Composer/AvidMediaComposer.app"] [--force]
"""
import argparse, json, mmap, os, re, shutil, sys

from google.protobuf import descriptor_pb2 as d

from . import config

NEEDLE = b"mcapi.MCAPI"

VALID = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15}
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
        try:
            if wt == 2:
                ln, j = varint(b, j); j += ln
            elif wt == 0:
                _, j = varint(b, j)
            else:
                break
        except ValueError:                  # ran into bytes that are not the schema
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
# Projects Binrunner may WRITE bins in. Duplicate your project in Finder (the duplicate shares its media), open the
# duplicate in Avid, and put the duplicate's folder path here,
# e.g. [~/Documents/Avid Projects/MyShow_BR]. Empty = read-only (nothing is ever written).
write_projects: []
# Never read or walk these folders. Network shares are always on this list.
# deny: [~/Private]
# Linked media on these is flagged as a crash risk. Network shares are always on this list.
# network: [/Volumes/SlowDrive]
# Network shares Binrunner may read after all.
# allow_network: [/Volumes/OurNAS]
# Your initials, for sequence labels.
# initials: AB
# music_registry may ask YouTube for the public title of a video ID it finds in a music file name.
# youtube_lookup: true
# Where interview transcripts live (<project>/<Interview>-transcript.timing.jsonl).
transcripts: ~/Movies/Binrunner Transcripts
# whisper.cpp for the transcribe tool:
# whisper_cli: whisper-cli
# whisper_model: ~/models/ggml-large-v3-turbo.bin
# Where exports land.
# outputs: ~/Movies/Binrunner Outputs
protoset: ~/.binrunner/mcapi/mcapi.protoset
"""


def remember(cfg, key, value):
    """Set one top-level `key` in the config file and leave every other line as it is."""
    line = f"{key}: {json.dumps(value)}\n"
    lines = open(cfg).read().splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    at = [i for i, x in enumerate(lines) if re.match(rf"{key}\s*:", x)]
    if at:
        lines[at[0]] = line
    else:
        lines.append(line)
    tmp = cfg + ".tmp"
    with open(tmp, "w") as f:
        f.writelines(lines)
    os.replace(tmp, cfg)
    print(f"saved {key} in {cfg}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="binrunner-setup", description=__doc__.split("\n")[0])
    ap.add_argument("--app", help="Media Composer, when it is not in the usual place (remembered in the config)")
    ap.add_argument("--out", help="folder for the API schema (remembered in the config)")
    ap.add_argument("--force", action="store_true", help="re-extract even if a protoset exists")
    a = ap.parse_args(argv)
    cfg = config.CONFIG
    os.makedirs(os.path.dirname(os.path.abspath(cfg)), exist_ok=True)
    if not os.path.exists(cfg):
        open(cfg, "w").write(CONFIG_TEMPLATE)
        print(f"wrote {cfg} (read-only until you name a duplicate project)")
    else:
        print(f"kept {cfg}")
    ex = os.path.join(os.path.dirname(os.path.abspath(cfg)), "examples")
    shutil.copytree(os.path.join(os.path.dirname(__file__), "examples"), ex, dirs_exist_ok=True)
    print(f"house rule examples are in {ex}")
    from . import compat
    a.app = os.path.abspath(os.path.expanduser(a.app)) if a.app else None
    a.out = os.path.abspath(os.path.expanduser(a.out)) if a.out else None
    if a.app and os.path.isdir(a.app):
        remember(cfg, "avid_app", a.app)
    if a.out:
        remember(cfg, "protoset", os.path.join(a.out, "mcapi.protoset"))
    a.app = a.app or compat.app_path()
    ps = os.path.join(a.out, "mcapi.protoset") if a.out else compat._schema_dir()[1]
    a.out = os.path.dirname(ps)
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
    if missing:
        print(f"the schema in this Media Composer is incomplete (missing: {', '.join(missing)}); nothing written")
        return 1
    os.makedirs(a.out, exist_ok=True)
    with open(ps + ".tmp", "wb") as f:
        f.write(fds.SerializeToString())
    os.replace(ps + ".tmp", ps)
    open(os.path.join(a.out, "methods.txt"), "w").write("\n".join(methods) + "\n")
    rec = compat.record_source(a.out, a.app, len(methods))
    gone = compat.missing_methods(set(methods))
    print(f"wrote {ps}: {len(methods)} API methods from {len(bins)} binary(ies)")
    v = rec.get("media_composer")
    if v and compat.major_minor(v) not in compat.TESTED:
        print(f"note: Media Composer {v} is not a tested version (tested: {', '.join(sorted(compat.TESTED))}); see COMPATIBILITY.md")
    for m, tools in gone.items():
        print(f"WARNING: this Media Composer has no API method {m}; affected: {'; '.join(tools)}")
    print("Next: open Media Composer, then add Binrunner to your MCP client (see README).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
