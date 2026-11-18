"""L0 sensing: is Avid running, is the API up, is Avid idle, which project is open.

Cheap and safe to call often. Never blocks longer than the gRPC timeout.
Learned in Phase 0: while any modal dialog is up, every MCAPI call hits
DEADLINE_EXCEEDED, so a timeout with Avid running reads as "modal/busy".
"""
import os, socket, subprocess, time
from dataclasses import dataclass, asdict, field

AVID_PROCESS = "AvidMediaComposer"


@dataclass
class AvidState:
    running: bool = False
    api_port_open: bool = False
    api_answering: bool = False
    busy_status: str = "unknown"      # Idle | Playing | ModalDialog | Busy | unknown
    project_path: str = ""
    project_name: str = ""
    windows: list = field(default_factory=list)
    checked_at: float = 0.0
    note: str = ""

    @property
    def idle(self):
        return self.api_answering and self.busy_status.lower() == "idle"

    def to_dict(self):
        d = asdict(self)
        d["idle"] = self.idle
        return d


def avid_running():
    r = subprocess.run(["/usr/bin/pgrep", "-x", AVID_PROCESS], capture_output=True)
    return r.returncode == 0


def port_open(host="127.0.0.1", port=9100, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def sense(client_factory=None, with_windows=False):
    st = AvidState(checked_at=time.time())
    st.running = avid_running()
    if not st.running:
        st.note = "Media Composer is not running"
        return st
    st.api_port_open = port_open()
    if not st.api_port_open:
        st.note = "Avid is running but :9100 is closed (still launching, or API disabled)"
        return st
    try:
        if client_factory is None:
            from .mcapi import MCAPI
            client_factory = MCAPI
        c = client_factory()
        info = c.call("GetAppInfo")
        st.api_answering = True
        body = info.get("body", info)
        # proto3 drops default enum values: no app_busy_status in the reply = Idle (0)
        st.busy_status = str(body.get("app_busy_status", "Idle")).replace("AppBusyStatus_", "")
        proj = c.call("GetOpenProjectInfo").get("body", {})
        st.project_path = proj.get("path", "")
        st.project_name = os.path.basename(st.project_path.rstrip("/"))
        if with_windows:
            w = c.call("GetListOfWindows").get("body", {})
            st.windows = w.get("windows", w.get("list_of_windows", []))
    except Exception as e:  # grpc errors carry their code in the repr
        msg = repr(e)
        if "DEADLINE_EXCEEDED" in msg:
            st.busy_status = "ModalDialog?"
            st.note = "API timed out: a modal dialog (or Select Project) is probably up"
        else:
            st.note = f"API error: {msg[:200]}"
    return st
