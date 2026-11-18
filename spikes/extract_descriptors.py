#!/usr/bin/env python3
"""Spike 1b: pull embedded protobuf FileDescriptorProtos out of a binary (no Avid running, no reflection).
Writes <out>/mcapi.protoset (usable with grpcurl -protoset) and <out>/methods.txt.
Usage: extract_descriptors.py <binary> [<binary>...] --out DIR
"""
import re, sys, os, argparse
from google.protobuf import descriptor_pb2 as d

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("binaries", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--package", default="mcapi")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    allfd = {}
    for p in a.binaries:
        for k, v in extract(p).items():
            if k not in allfd or allfd[k].ByteSize() < v.ByteSize():
                allfd[k] = v
    keep = {k: v for k, v in allfd.items() if v.package.startswith(a.package)}
    # pull in dependencies we also found (e.g. google/protobuf/*.proto, shared types)
    todo = list(keep.values())
    while todo:
        for dep in todo.pop().dependency:
            if dep in allfd and dep not in keep:
                keep[dep] = allfd[dep]; todo.append(allfd[dep])
    missing = sorted({dep for v in keep.values() for dep in v.dependency if dep not in keep})
    fds = d.FileDescriptorSet()
    # dependencies first
    order, seen = [], set()
    def visit(n):
        if n in seen or n not in keep: return
        seen.add(n)
        for dep in keep[n].dependency: visit(dep)
        order.append(keep[n])
    for n in keep: visit(n)
    for fd in order:
        for i, dep in enumerate(fd.dependency):
            pass
        fds.file.append(fd)
    open(os.path.join(a.out, "mcapi.protoset"), "wb").write(fds.SerializeToString())
    lines = [f"# files: {len(keep)}  missing deps: {missing or 'none'}"]
    for fd in order:
        lines.append(f"## {fd.name}  package={fd.package}  messages={len(fd.message_type)}")
        for s in fd.service:
            lines.append(f"service {fd.package}.{s.name}: {len(s.method)} methods")
            for mth in s.method:
                lines.append(f"  {mth.name}({mth.input_type}) -> {mth.output_type}")
    open(os.path.join(a.out, "methods.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines[:5]), f"\n... {sum(len(s.method) for fd in order for s in fd.service)} methods total")


if __name__ == "__main__":
    main()
