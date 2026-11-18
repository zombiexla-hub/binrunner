#!/usr/bin/env python3
"""Print a message and everything it references, recursively, from a protoset.
Usage: dump_schema.py <protoset> <MessageName> [...]   (names without 'mcapi.')"""
import sys
from google.protobuf import descriptor_pb2 as d, descriptor_pool, message_factory  # noqa

fds = d.FileDescriptorSet.FromString(open(sys.argv[1], "rb").read())
pool = descriptor_pool.DescriptorPool()
for f in fds.file:
    pool.Add(f)
seen = set()
T = {1: "double", 2: "float", 3: "int64", 4: "uint64", 5: "int32", 8: "bool", 9: "string", 12: "bytes", 13: "uint32"}


def show(full, depth=0):
    if full in seen:
        return
    seen.add(full)
    try:
        m = pool.FindMessageTypeByName(full)
    except KeyError:
        e = pool.FindEnumTypeByName(full)
        print(f"enum {e.name} {{ " + ", ".join(f"{v.name}={v.number}" for v in e.values) + " }")
        return
    print(f"message {m.name} {{")
    refs = []
    for fld in m.fields:
        rep = "repeated " if fld.is_repeated else ""
        if fld.message_type:
            t = fld.message_type.full_name; refs.append(t)
        elif fld.enum_type:
            t = fld.enum_type.full_name; refs.append(t)
        else:
            t = T.get(fld.type, str(fld.type))
        print(f"  {rep}{t.replace('mcapi.', '')} {fld.name} = {fld.number};")
    print("}")
    for r in refs:
        show(r, depth + 1)


for n in sys.argv[2:]:
    show(n if "." in n else "mcapi." + n)
