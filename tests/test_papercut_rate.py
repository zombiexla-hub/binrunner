"""Avid writes 23.976 clips as 23.976 or 23.9765; both are the same rate, 24 is not."""
from avidmcp.papercut import same_rate


def test_both_spellings_of_23976_are_one_rate():
    assert same_rate(23.976, 23.9765)
    assert same_rate(24000 / 1001, 23.976)


def test_24_and_25_are_other_rates():
    assert not same_rate(23.976, 24)
    assert not same_rate(24, 25)
    assert not same_rate(29.97, 30)
