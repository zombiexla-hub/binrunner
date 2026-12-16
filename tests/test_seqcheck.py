"""Avid's own sequence rules (seqcheck). Sequences are built in memory with pyavb; no Avid, no project."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from avb.file import AVBFile

from avidmcp import seqcheck

SCRATCH = os.path.expanduser("~/.binrunner/scratch/online/")


class Build:
    """One 25 fps sequence: V1 = filler(0), clip(100), clip(50), filler(0)."""
    def __init__(self):
        self.f = AVBFile()
        self.mob = self.f.create.Composition(mob_type="CompositionMob")
        self.mob.edit_rate, self.mob.name = 25, "CUT"
        self.seq = self.track(1, [self.filler(0), self.clip(100), self.clip(50), self.filler(0)])
        self.mob.length = 150

    def make(self, cls, length, kind="picture", rate=25):
        c = getattr(self.f.create, cls)(edit_rate=rate, media_kind=kind)
        c.length = length
        return c

    def filler(self, n, **k):
        return self.make("Filler", n, **k)

    def clip(self, n, **k):
        return self.make("SourceClip", n, **k)

    def trans(self, n, **k):
        return self.make("TransitionEffect", n, **k)

    def track(self, index, comps, kind="picture"):
        seq = self.f.create.Sequence(edit_rate=25, media_kind=kind)
        seq.components.extend(comps)
        t = self.f.create.Track()
        t.index, t.component = index, seq
        self.mob.tracks.append(t)
        return seq

    def rules(self):
        return sorted({r for r, _w, _what in seqcheck.check_mob(self.mob)})


def test_a_plain_cut_passes():
    b = Build()
    assert b.rules() == [] and seqcheck.shared([b.mob]) == []


def test_a_real_dissolve_passes():
    b = Build()
    b.seq.components[:] = [b.filler(0), b.clip(100), b.trans(10), b.clip(60), b.filler(0)]
    assert b.rules() == []


@pytest.mark.parametrize("rule,breaker", [
    ("S1", lambda b: b.seq.components.pop(0)),                                   # no head filler
    ("S1", lambda b: b.seq.components.pop()),                                    # no tail filler
    ("S2", lambda b: b.seq.components.insert(2, b.clip(0))),                     # zero-length clip mid-track
    ("S7", lambda b: b.seq.components.insert(1, b.trans(4))),                    # dissolve against the empty head filler
    ("S3", lambda b: b.seq.components.append(b.trans(4))),                       # transition as the last component
    ("S3", lambda b: b.seq.components.__setitem__(slice(2, 2), [b.trans(4), b.trans(4)])),   # two in a row
    ("S5", lambda b: b.seq.components.insert(2, b.clip(10, kind="sound"))),      # audio clip on a video track
    ("S5", lambda b: b.seq.components.insert(2, b.clip(10, rate=24))),           # 24 fps clip in a 25 fps track
    ("S7", lambda b: b.seq.components.__setitem__(slice(2, 2), [b.trans(120)])), # dissolve longer than a neighbour
    ("T2", lambda b: setattr(b.mob, "length", 149)),                             # track longer than the sequence
])
def test_each_rule_fires(rule, breaker):
    b = Build()
    breaker(b)
    assert rule in b.rules()


def test_sequence_inside_a_sequence():
    b = Build()
    inner = b.f.create.Sequence(edit_rate=25, media_kind="picture")
    inner.components.extend([b.filler(0), b.clip(10), b.filler(0)])
    b.seq.components.insert(2, inner)
    assert "S4" in b.rules()


def test_track_without_a_segment():
    b = Build()
    t = b.f.create.Track()
    t.index = 2
    b.mob.tracks.append(t)
    assert "T1" in b.rules()
    t.control_code = 1                      # a control track has no component by design
    assert "T1" not in b.rules()


def test_one_holder_per_object():
    """The 2026-11-13 crash: a new track given another track's session attributes."""
    b = Build()
    b.track(2, [b.filler(0), b.clip(150), b.filler(0)])
    t1, t2 = b.mob.tracks
    t1.session_attr = b.f.create.Attributes()
    assert seqcheck.shared([b.mob]) == []
    t2.session_attr = t1.session_attr
    found = seqcheck.shared([b.mob])
    assert [r for r, _w, _what in found] == ["O1"] and "session_attr" in found[0][2]


def test_one_clip_in_two_places_is_two_holders():
    b = Build()
    b.seq.components.insert(3, b.seq.components[1])
    assert [r for r, *_ in seqcheck.shared([b.mob])] == ["O1"]


@pytest.mark.skipif(not os.path.exists(SCRATCH + "crashed_edit_261113.avb"), reason="scratch bins absent")
def test_the_bin_that_crashed_avid_is_flagged_and_its_fix_is_not():
    bad = seqcheck.check_file(SCRATCH + "crashed_edit_261113.avb")
    assert not bad["ok"] and bad["by_rule"] == {"O1": 1}
    assert seqcheck.check_file(SCRATCH + "out2.avb")["ok"]
