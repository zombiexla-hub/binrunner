"""Minimal client for Media Composer's local MCAPI gRPC endpoint (127.0.0.1:9100).

The schema is NOT shipped: it is extracted from the user's own Media Composer binary
(spikes/extract_descriptors.py) into a local protoset. Nothing from Avid is redistributed.
"""
import json, os, grpc
from google.protobuf import descriptor_pb2, descriptor_pool, json_format, message_factory

def _default_protoset():
    """Setting `protoset` (env BINRUNNER_PROTOSET), else ~/.binrunner/mcapi/mcapi.protoset, which
    `python spikes/extract_descriptors.py --out ~/.binrunner/mcapi` writes from your own Media Composer."""
    from . import config
    return os.path.expanduser(config.setting("protoset", "~/.binrunner/mcapi/mcapi.protoset"))


DEFAULT_PROTOSET = _default_protoset()
ADDR = os.environ.get("MCAPI_ADDR", "127.0.0.1:9100")


class MCAPI:
    def __init__(self, protoset=DEFAULT_PROTOSET, addr=ADDR, timeout=6.0):
        fds = descriptor_pb2.FileDescriptorSet.FromString(open(protoset, "rb").read())
        self.pool = descriptor_pool.DescriptorPool()
        for f in fds.file:
            self.pool.Add(f)
        self.svc = self.pool.FindServiceByName("mcapi.MCAPI")
        self.channel = grpc.insecure_channel(addr)
        self.timeout = timeout

    def methods(self):
        return [m.name for m in self.svc.methods]

    # Learned 2026-10-13: GetBins(project_path="/") makes MC 26.8 recurse the whole disk and crash
    # (SIGTRAP in CoreMacDirLocator::ReadDir via MCAPI_GetBins::Prepare). Folder-ish args must be
    # project-relative; never absolute, never "..".
    PROJECT_RELATIVE = ("project_path", "folder_path")

    def _guard(self, method, body):
        for k in self.PROJECT_RELATIVE:
            v = (body or {}).get(k)
            if v and (v.startswith("/") or ".." in v.split("/")):
                raise ValueError(f"{method}: {k}={v!r} refused (must be project-relative)")

    def call(self, method, body=None, header=None):
        """body/header are dicts (proto field names). Returns the response as a dict."""
        self._guard(method, body)
        m = self.svc.FindMethodByName(method)
        if m is None:
            raise KeyError(f"unknown method {method}")
        Req = message_factory.GetMessageClass(m.input_type)
        Resp = message_factory.GetMessageClass(m.output_type)
        payload = {}
        if header:
            payload["header"] = header
        if body and "body" in m.input_type.fields_by_name:
            payload["body"] = body
        req = json_format.ParseDict(payload, Req())
        rpc = self.channel.unary_unary(f"/mcapi.MCAPI/{method}",
                                       request_serializer=Req.SerializeToString,
                                       response_deserializer=Resp.FromString)
        resp = rpc(req, timeout=self.timeout)
        return json_format.MessageToDict(resp, preserving_proto_field_name=True)

    def stream(self, method, body=None, header=None):
        """Server-streaming methods (GetListOfBinItems, GetMobInfo, GetBins, GetValues): a list of
        response bodies, one per streamed message."""
        self._guard(method, body)
        m = self.svc.FindMethodByName(method)
        if m is None:
            raise KeyError(f"unknown method {method}")
        Req = message_factory.GetMessageClass(m.input_type)
        Resp = message_factory.GetMessageClass(m.output_type)
        payload = {}
        if header:
            payload["header"] = header
        if body and "body" in m.input_type.fields_by_name:
            payload["body"] = body
        req = json_format.ParseDict(payload, Req())
        rpc = self.channel.unary_stream(f"/mcapi.MCAPI/{method}",
                                        request_serializer=Req.SerializeToString,
                                        response_deserializer=Resp.FromString)
        return [json_format.MessageToDict(r, preserving_proto_field_name=True).get("body", {})
                for r in rpc(req, timeout=self.timeout)]


if __name__ == "__main__":  # python -m avidmcp.mcapi Method '{"json":"body"}'
    import sys
    c = MCAPI()
    if len(sys.argv) < 2:
        print("\n".join(c.methods())); sys.exit()
    print(json.dumps(c.call(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}), indent=2))
