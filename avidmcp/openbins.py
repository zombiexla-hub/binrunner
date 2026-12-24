"""Which bins are open in Avid right now (spike 9 → L0 sensing).

Two independent signals:
  windows : GetListOfWindows, type "Bins". Name = bin name, "* " prefix = unsaved changes.
            Cheap, one call, but carries no path (same-named bins in two folders are ambiguous).
  probe   : GetListOfBinItems on a bin PATH. MC answers ErrorType 50 "Bin is not open" for a
            closed bin. Authoritative per path; read-only; one call per bin.
open_bins() uses windows for the fast answer and the probe to resolve name collisions.
"""
import os, glob
from google.protobuf import json_format, message_factory

NOT_OPEN = "Bin is not open"


def window_bins(c):
    out = {}
    for w in c.call("GetListOfWindows", {}).get("body", {}).get("windows", []):
        if w.get("type") != "Bins":
            continue
        name = w.get("name") or ""
        dirty = name.startswith("* ")
        out[name[2:] if dirty else name] = {"window_id": w.get("id"), "unsaved": dirty,
                                            "visible": bool(w.get("visibility"))}
    return out


def probe(c, bin_path, timeout=4.0):
    """True = open, False = closed, None = unknown (API blocked / other error)."""
    m = c.svc.FindMethodByName("GetListOfBinItems")
    Req, Resp = message_factory.GetMessageClass(m.input_type), message_factory.GetMessageClass(m.output_type)
    req = json_format.ParseDict({"body": {"bin_path": bin_path, "bin_flags": ["sequences"]}}, Req())
    rpc = c.channel.unary_stream("/mcapi.MCAPI/GetListOfBinItems", request_serializer=Req.SerializeToString,
                                 response_deserializer=Resp.FromString)
    call = rpc(req, timeout=timeout)
    try:
        for _ in call:
            break
        return True
    except Exception as e:
        return False if NOT_OPEN in str(e) else None
    finally:
        call.cancel()


def project_bins(project_dir):
    return sorted(p for p in glob.glob(os.path.join(glob.escape(project_dir), "**", "*.avb"), recursive=True)
                  if f"{os.sep}Trash{os.sep}" not in p)


def open_bins(c, project_dir):
    wins = window_bins(c)
    bins = project_bins(project_dir)
    by_name = {}
    for p in bins:
        by_name.setdefault(os.path.basename(p)[:-4], []).append(p)
    out = []
    for name, info in wins.items():
        paths = by_name.get(name, [])
        if len(paths) > 1:
            paths = [p for p in paths if probe(c, p)]
        out.append({"bin": name, "path": os.path.relpath(paths[0], project_dir) if len(paths) == 1 else None,
                    "ambiguous": len(paths) > 1, **info})
    return out
