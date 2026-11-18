"""Shared-owner check. Uses local scratch bins (never committed); skips if absent."""
import os, pytest
from avidmcp import avb_integrity as I

D = os.path.expanduser('~/.binrunner/scratch/online/')
need = pytest.mark.skipif(not os.path.exists(D + 'in.avb'), reason='scratch bins absent')

@need
def test_crashed_edit_is_flagged():
    r = I.compare(D + 'in.avb', D + 'crashed_edit_261113.avb')
    assert not r['ok'] and r['new_shared']

@need
def test_fixed_edit_passes():
    assert I.compare(D + 'in.avb', D + 'out2.avb')['ok']
