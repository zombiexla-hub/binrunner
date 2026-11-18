"""Mob ids come in two spellings for the same mob.

API (MCAPI):  060a2b340101010001010f0013-000000-d833f7c9ce5fd3f9-60a3229fa673-f3c9
pyavb:        urn:smpte:umid:060a2b34.01010100.01010f00.13000000.d833f7c9.ce5fd3f9.60a3229f.a673f3c9
Verified equal on the pilot show 2026-11-02 (derived API id == id returned by GetListOfBinItems).
"""
_PREFIXES = ("urn:smpte:umid:",)


def norm_id(mob_id):
    """64 lower-case hex chars, whatever the spelling."""
    s = str(mob_id or "").lower()
    for p in _PREFIXES:
        if s.startswith(p):
            s = s[len(p):]
    return "".join(ch for ch in s if ch in "0123456789abcdef")


def api_id(mob_id):
    """The API's dashed spelling."""
    h = norm_id(mob_id)
    if len(h) != 64:
        return str(mob_id)
    return f"{h[:26]}-{h[26:32]}-{h[32:48]}-{h[48:60]}-{h[60:64]}"


def same(a, b):
    return norm_id(a) == norm_id(b) and bool(norm_id(a))
