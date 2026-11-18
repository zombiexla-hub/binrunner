"""Binrunner's own small store (SQLite, local disk only).

Holds bin snapshots (for what_changed), the MXF media index cache, and run
receipts. It never stores anything inside an Avid project folder.
"""
import json, os, sqlite3, time

DB = os.path.expanduser(os.environ.get("BINRUNNER_DB", "~/.binrunner/binrunner.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY, project TEXT, bin_path TEXT, sha256 TEXT,
  read_at TEXT, item_count INTEGER, body TEXT);
CREATE INDEX IF NOT EXISTS snap_bin ON snapshots(bin_path, id);
CREATE TABLE IF NOT EXISTS mxf_index (
  path TEXT PRIMARY KEY, size INTEGER, mtime REAL, umids TEXT);
CREATE TABLE IF NOT EXISTS pair_cache (key TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, tool TEXT, project TEXT, started REAL, finished REAL,
  ok INTEGER, summary TEXT, body TEXT);
"""


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.executescript(SCHEMA)
    return con


def save_snapshot(con, project, snap):
    last = con.execute("SELECT sha256 FROM snapshots WHERE bin_path=? ORDER BY id DESC LIMIT 1",
                       (snap.path,)).fetchone()
    if last and last[0] == snap.sha256:
        return False  # unchanged since the last snapshot
    con.execute("INSERT INTO snapshots(project,bin_path,sha256,read_at,item_count,body) VALUES(?,?,?,?,?,?)",
                (project, snap.path, snap.sha256, snap.read_at, len(snap.items),
                 json.dumps(snap.to_dict())))
    con.commit()
    return True


def mark_gone(con, project, bin_path):
    """Tombstone: the bin was reported gone; do not report it again unless it comes back and goes again."""
    con.execute("INSERT INTO snapshots(project,bin_path,sha256,read_at,item_count,body) VALUES(?,?,?,?,?,?)",
                (project, bin_path, "GONE", time.strftime("%Y-%m-%dT%H:%M:%S"), 0, json.dumps({"gone": True, "items": []})))
    con.commit()


def live_bin_paths(con, project):
    """Bins whose latest snapshot is not a 'gone' tombstone."""
    rows = con.execute("SELECT bin_path, sha256 FROM snapshots s WHERE project=? AND id = "
                       "(SELECT MAX(id) FROM snapshots WHERE bin_path=s.bin_path)", (project,)).fetchall()
    return {r[0] for r in rows if r[1] != "GONE"}


def snapshots_for(con, bin_path, limit=2):
    rows = con.execute("SELECT read_at, body FROM snapshots WHERE bin_path=? ORDER BY id DESC LIMIT ?",
                       (bin_path, limit)).fetchall()
    return [(r[0], json.loads(r[1])) for r in rows]


def log_run(con, tool, project, started, ok, summary, body=None):
    con.execute("INSERT INTO runs(tool,project,started,finished,ok,summary,body) VALUES(?,?,?,?,?,?,?)",
                (tool, project, started, time.time(), int(bool(ok)), summary,
                 json.dumps(body) if body is not None else None))
    con.commit()
