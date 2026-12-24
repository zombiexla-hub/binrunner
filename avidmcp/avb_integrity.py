"""Bin-file integrity checks for pyavb edits (online_cleanup, any bin write).

Rule (11-13 crash): after an edit, no stored object may gain a second owner.
Avid frees owned objects on CloseBin; two owners -> double free -> SIGSEGV.
"""
from __future__ import annotations
from collections import Counter, defaultdict
import avb
from avb.core import AVBObject, AVBPropertyData, AVBRefList

NODE = (AVBObject, AVBPropertyData, AVBRefList)  # both can be stored objects with an instance_id


def _children(value):
    if isinstance(value, NODE):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _children(v)
    elif isinstance(value, (list, tuple)) or (hasattr(value, '__iter__') and not isinstance(value, (str, bytes, bytearray))):
        try:
            for v in value:
                yield from _children(v)
        except TypeError:
            return


def _iid(obj):
    try:
        return obj.instance_id
    except AttributeError:
        return None  # inline object (e.g. BinItem): not separately stored/owned


def owner_map(path: str) -> dict[int, list[tuple[int, str, str]]]:
    """instance_id -> [(owner instance_id, owner class, property name)].

    Inline objects without an instance_id are walked through; ownership is
    credited to the nearest stored ancestor.
    """
    owners: dict[int, list] = defaultdict(list)
    seen: set[int] = set()
    with avb.open(path) as f:
        stack = [(f.content, _iid(f.content), type(f.content).__name__)]
        while stack:
            obj, owner_iid, owner_cls = stack.pop()
            iid = _iid(obj)
            if iid is not None:
                if iid in seen:
                    continue
                seen.add(iid)
                owner_iid, owner_cls = iid, type(obj).__name__
            props = (obj.items() if isinstance(obj, AVBPropertyData)
                     else [("item", list(obj))] if isinstance(obj, AVBRefList)      # a stored list, e.g. ParameterList
                     else obj.property_data.items())
            for name, val in list(props):
                for ch in _children(val):
                    ciid = _iid(ch)
                    if ciid is not None:
                        owners[ciid].append((owner_iid, owner_cls, name))
                    stack.append((ch, owner_iid, owner_cls))
    return dict(owners)


def shared(owners) -> dict[int, list]:
    return {i: o for i, o in owners.items() if len(o) > 1}


def _kinds(sh):
    """Shared objects described by who holds them. pyavb numbers objects anew on every write, so the numbers of two
    files cannot be compared."""
    return Counter(tuple(sorted((cls, name) for _, cls, name in o)) for o in sh.values())


def compare(before: str, after: str) -> dict:
    """Pass if the edited file has no multi-owned object of a kind (classes and slots that hold it) the original did
    not have, and no more of any kind."""
    b, a = shared(owner_map(before)), shared(owner_map(after))
    new = _kinds(a) - _kinds(b)
    return {"before_shared": len(b), "after_shared": len(a),
            "new_shared": {" + ".join(f"{c}.{n}" for c, n in k): v for k, v in new.items()}, "ok": not new}
