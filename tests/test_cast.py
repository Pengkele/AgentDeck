"""Check the display migration independently of the pinned legacy deck."""
from collections import Counter
from types import SimpleNamespace

import pytest

from agentx import handoff
from agentx.nicknames import _CATALOG, _deck, costume, legacy_nickname, nickname

TASK = "7ad3a26e-ce59-41ff-8d82-631e3fd5528a"
SEATS = [(role, number) for number in range(1, 33)
         for role in ("lead", "scout", "supervisor", "executor", "acceptor", "interpreter")]


def test_balanced_international_cast_has_distinct_aliases_and_independent_costumes():
    catalog = [name for _, names in _CATALOG for name in names]
    assert len(catalog) == len(set(catalog)) == 352
    assert not {"姚明", "钱学森", "王菲", "周杰伦", "屠呦呦"}.intersection(catalog)
    assert all(name.isprintable() and len(name) <= 6 for name in catalog)
    deck = {seat: nickname(TASK, *seat) for seat in SEATS}
    assert len({name for name, _ in deck.values()}) == len(SEATS)
    assert len({kind for _, kind in deck.values()}) == 11
    for role, _ in SEATS[:6]:
        counts = Counter(kind for (job, _), (_, kind) in deck.items() if job == role)
        assert max(counts.values()) - min(counts.values()) == 1
    _deck.cache_clear()
    assert deck == {seat: nickname(TASK, *seat) for seat in reversed(SEATS)}
    assert deck != {seat: nickname(TASK + "b", *seat) for seat in SEATS}
    art = [costume(TASK, *seat) for seat in SEATS]
    assert set(n % 16 for n in art) == set(range(16))
    assert art == [costume(TASK, *seat) for seat in SEATS]
    assert art != [costume("new", *seat) for seat in SEATS]
    for args in [("", "lead", 1), (TASK, "unknown", 2), (TASK, "lead", True), (TASK, "scout", 33)]:
        for function in (costume, nickname):
            with pytest.raises(ValueError):
                function(*args)


def test_relabel_only_generated_handoffs_preserving_user_text():
    role = "supervisor"
    rotation = SimpleNamespace(key=(TASK, 1), unavailable={(role, 1): "quota"},
                               coverage={(role, 1, "review"): 2}, name=lambda r, n: nickname(TASK, r, n)[0])
    a, b = (legacy_nickname(TASK, role, n)[0] for n in (1, 2))
    before = f"用户原文 {a}{b}\n\n同岗位接替\n监督人 1 · {a}额度或频率受限，由{b}接手"
    shown = handoff.Rotation.relabel(rotation, before)
    assert shown == f"用户原文 {a}{b}" + handoff.Rotation.summary(rotation)
    assert handoff.Rotation.relabel(rotation, shown) == shown
