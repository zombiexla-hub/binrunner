"""Binrunner's real MCP server over stdio with the export tidy faked (for test_confirm's wire test)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import aafexports, server

MOVES = {"CURRENT CUT.avb": ["SHOW_260101.Exported.01"]}
MARK = os.environ["BR_TEST_WRITE_MARK"]


def fake(project, apply_=False):
    if apply_:
        with open(MARK, "a") as f:
            f.write("write\n")
        return {"project": "Show_BR", "ok": True, "receipts": []}
    return {"project": "Show_BR", "mode": "plan only", "would_move": MOVES, "dest": "AAF EXPORTS"}


aafexports.tidy_exports = fake
server.main()
