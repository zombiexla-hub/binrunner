"""Write confirm gate (MCP elicitation) on tidy_exports: no Avid, no project. The bin work is faked; the
MCP round trip is real (in-process client)."""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from mcp import Client
from mcp.types import ElicitResult

from avidmcp import aafexports, config, confirm, server

PLAN = {"CURRENT CUT.avb": ["SHOW_260101.Exported.01"], "OLD CUTS.avb": []}


class Fake:
    """Stands in for aafexports.tidy_exports: counts writes, serves plans (a list = one plan per call)."""
    def __init__(self, plans=None):
        self.plans, self.writes, self.plan_calls = plans, 0, 0

    def __call__(self, project, apply_=False):
        if apply_:
            self.writes += 1
            return {"project": "Show_BR", "ok": True, "receipts": []}
        self.plan_calls += 1
        moves = PLAN if self.plans is None else self.plans[min(self.plan_calls, len(self.plans)) - 1]
        return {"project": "Show_BR", "mode": "plan only", "would_move": moves, "dest": "AAF EXPORTS"}


class Editor:
    """The client side: answers each confirm and keeps what it was asked."""
    def __init__(self, action="accept", content=None):
        self.action, self.content, self.asked = action, content, []

    async def __call__(self, context, params):
        self.asked.append(params.message)
        content = ({"apply": True} if self.content is None else self.content) if self.action == "accept" else None
        return ElicitResult(action=self.action, content=content)


def call(monkeypatch, fake, editor=None, apply=True, mode=None):
    monkeypatch.setattr(aafexports, "tidy_exports", fake)
    monkeypatch.setattr(config, "_cache", None)
    if mode is None:
        monkeypatch.delenv("BINRUNNER_CONFIRM_WRITES", raising=False)
    else:
        monkeypatch.setenv("BINRUNNER_CONFIRM_WRITES", mode)

    async def go():
        async with Client(server.mcp, elicitation_callback=editor) as c:
            r = await c.call_tool("tidy_exports", {"project": "Show", "apply": apply})
            assert not r.is_error, r.content
            return r.structured_content or json.loads(r.content[0].text)
    return asyncio.run(go())


def test_accept_writes_once(monkeypatch):
    fake, ed = Fake(), Editor("accept")
    out = call(monkeypatch, fake, ed)
    assert out["ok"] is True and fake.writes == 1
    assert len(ed.asked) == 1
    assert "Show_BR" in ed.asked[0] and "move 1 '.Exported' copy" in ed.asked[0] and "CURRENT CUT.avb (1)" in ed.asked[0]


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_decline_or_cancel_writes_nothing(monkeypatch, action):
    fake, ed = Fake(), Editor(action)
    out = call(monkeypatch, fake, ed)
    assert fake.writes == 0 and out["ok"] is False and out["declined"] is True
    assert "nothing was written" in out["refused"]


def test_accept_with_box_unticked_writes_nothing(monkeypatch):
    fake = Fake()
    out = call(monkeypatch, fake, Editor("accept", {"apply": False}))
    assert fake.writes == 0 and out["declined"] is True


def test_plan_only_never_asks(monkeypatch):
    fake, ed = Fake(), Editor()
    out = call(monkeypatch, fake, ed, apply=False)
    assert out["mode"] == "plan only" and ed.asked == [] and fake.writes == 0


def test_nothing_to_move_never_asks(monkeypatch):
    fake, ed = Fake(plans=[{"CURRENT CUT.avb": []}]), Editor()
    call(monkeypatch, fake, ed)
    assert ed.asked == [] and fake.writes == 1  # the tool runs and finds nothing


def test_client_that_cannot_ask_auto_keeps_the_apply_flag(monkeypatch):
    fake = Fake()
    out = call(monkeypatch, fake, editor=None)
    assert fake.writes == 1 and out["ok"] is True


def test_client_that_cannot_ask_always_is_refused(monkeypatch):
    fake = Fake()
    out = call(monkeypatch, fake, editor=None, mode="always")
    assert fake.writes == 0 and out["ok"] is False and "cannot ask" in out["refused"]


def test_never_mode_does_not_ask(monkeypatch):
    fake, ed = Fake(), Editor()
    call(monkeypatch, fake, ed, mode="never")
    assert ed.asked == [] and fake.writes == 1


def test_a_yes_is_bound_to_the_plan_it_was_asked_for(monkeypatch):
    """The plan changes between the ask and the retry: the old yes is dropped and the new plan is asked."""
    grown = {"CURRENT CUT.avb": ["SHOW_260101.Exported.01", "SHOW_260101.Exported.02"]}
    fake, ed = Fake(plans=[PLAN, grown]), Editor("accept")
    call(monkeypatch, fake, ed)
    assert len(ed.asked) == 2 and "move 1 " in ed.asked[0] and "move 2 " in ed.asked[1]
    assert fake.writes == 1


def test_bad_mode_is_an_error_not_an_open_gate(monkeypatch):
    monkeypatch.setenv("BINRUNNER_CONFIRM_WRITES", "sometimes")
    with pytest.raises(RuntimeError):
        confirm.mode()


def test_yaml_booleans(monkeypatch):
    monkeypatch.delenv("BINRUNNER_CONFIRM_WRITES", raising=False)
    monkeypatch.setattr(config, "_cache", {"confirm_writes": False})
    assert confirm.mode() == "never"
    monkeypatch.setattr(config, "_cache", {"confirm_writes": True})
    assert confirm.mode() == "always"


def test_confirm_is_not_a_model_argument():
    async def go():
        async with Client(server.mcp) as c:
            tools = (await c.list_tools()).tools
            return next(t for t in tools if t.name == "tidy_exports").input_schema
    assert "confirmed" not in asyncio.run(go()).get("properties", {})


@pytest.mark.parametrize("action,writes", [("accept", 1), ("decline", 0)])
def test_over_stdio_on_the_new_protocol(tmp_path, action, writes):
    """Same gate through a real subprocess and JSON-RPC, as a desktop client would run it."""
    from mcp import StdioServerParameters
    mark = tmp_path / "writes.txt"
    here = os.path.dirname(os.path.abspath(__file__))
    env = dict(os.environ, BR_TEST_WRITE_MARK=str(mark))
    env.pop("BINRUNNER_CONFIRM_WRITES", None)
    params = StdioServerParameters(command=sys.executable, args=[os.path.join(here, "stdio_fake_server.py")], env=env)
    ed = Editor(action)

    async def go():
        async with Client(params, elicitation_callback=ed) as c:
            r = await c.call_tool("tidy_exports", {"project": "Show", "apply": True})
            return c.session.protocol_version, r.structured_content or json.loads(r.content[0].text)
    version, out = asyncio.run(go())
    assert version == "2026-07-28"
    assert len(ed.asked) == 1
    assert (mark.read_text().count("write") if mark.exists() else 0) == writes
    assert out["ok"] is (action == "accept")


def test_status_reports_the_client(monkeypatch):
    from avidmcp import tools
    monkeypatch.setattr(tools, "status", lambda: {"avid": "stub"})
    monkeypatch.delenv("BINRUNNER_CONFIRM_WRITES", raising=False)

    async def go(editor):
        async with Client(server.mcp, elicitation_callback=editor) as c:
            r = await c.call_tool("status", {})
            return (r.structured_content or json.loads(r.content[0].text))["client"]
    yes, no = asyncio.run(go(Editor())), asyncio.run(go(None))
    assert yes["can_confirm"] is True and no["can_confirm"] is False
    assert yes["protocol"] == "2026-07-28" and yes["confirm_writes"] == "auto"


def test_a_wrong_project_name_is_said_in_plain_words(monkeypatch):
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", "/nonexistent")

    async def go():
        async with Client(server.mcp) as c:
            return [(await c.call_tool(t, a)).content[0].text for t, a in
                    (("list_bins", {"project": "Shwo"}), ("version_cut", {"project": "Shwo", "apply": True}))]
    for text in asyncio.run(go()):
        assert "no Avid project matching 'Shwo'" in text
