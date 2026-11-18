"""Linked clips Avid calls Offline while the file is on disk (R0, live session only).

Seen 2026-11-02: every linked MUSIC clip showed `Offline = A1-2` in Avid although the files were
there — the media drive had been remounted after Avid opened the bins. A file-level check says
"online", so only Avid's own Offline column can catch it. Fix is the editor's (reopen the bin or
relaunch Avid); Binrunner never relinks.

Asks Avid per clip via GetMobInfo (column "Offline"); only clips in bins open in Avid, capped.
"""
import os

from . import binread
from .mobid import api_id


def stale_offline(clips, offline_col):
    """clips: [{name, mob_id, media}] ; offline_col: {mob_id: str Avid 'Offline' value}.
    -> names whose every linked file exists but Avid shows an Offline value."""
    out = []
    for c in clips:
        linked = [m for m in c.get("media") or [] if m.get("kind") == "linked"]
        if not linked or not all(m.get("exists") is True for m in linked):
            continue
        v = (offline_col.get(c["mob_id"]) or "").strip()
        if v:
            out.append((c["name"], v))
    return out


def check(c, project_dir, open_bins, max_clips=300):
    """c: MCAPI client; open_bins: open_bins() rows (with relative 'path')."""
    clips, cols, asked, errors = [], {}, 0, 0
    for b in open_bins:
        if not b.get("path"):
            continue
        snap = binread.read_bin(os.path.join(project_dir, b["path"]), with_media=True)
        for it in snap.items:
            if it.kind != "clip" or not any(m["kind"] == "linked" and m["exists"] for m in it.media):
                continue
            if asked >= max_clips:
                break
            asked += 1
            try:
                rows = c.stream("GetMobInfo", {"mob_id": api_id(it.mob_id), "only_visible_columns": False,
                                               "includes_empty_columns": False})
                cols[it.mob_id] = next((r.get("column_value") for r in rows if r.get("column_name") == "Offline"), "")
            except Exception:
                errors += 1
            clips.append({"name": it.name, "mob_id": it.mob_id, "media": it.media, "bin": b["bin"]})
    return {"asked": asked, "errors": errors, "stale": stale_offline(clips, cols), "capped": asked >= max_clips}
