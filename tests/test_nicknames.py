from collections import Counter
from hashlib import sha256
import json

import pytest

from agentx.nicknames import _CATALOG_V1, _deck_v1, legacy_nickname as nickname


TASK = "7ad3a26e-ce59-41ff-8d82-631e3fd5528a"
OTHER = "25327622-b6ab-4e83-95ff-8c400dadba93"
ROLES = ("lead", "scout", "supervisor", "executor", "acceptor")
CATEGORIES = {"球星", "歌手", "科学家"}
SEATS = [(role, index) for role in ROLES for index in range(1, 33)]


def digest(value):
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def test_catalog_unique_compact_and_frozen():
    assert {category for category, _ in _CATALOG_V1} == CATEGORIES
    names = [name for _, group in _CATALOG_V1 for name in group]
    assert len(names) == len(set(names)) == 288
    assert all(2 <= len(name) <= 5 and name.isprintable() for name in names)
    # Pin the reviewed list, including names unused by the compatibility fixture.
    assert digest(_CATALOG_V1) == "b913b64fb776bdc606b18efbf47bc8310f01321a23c7887da13a8ea1ac37cc99"


@pytest.mark.parametrize("task", [TASK, OTHER, "a legacy local task"])
def test_every_seat_has_a_unique_name_and_balanced_category(task):
    by_name = {name: category for category, names in _CATALOG_V1 for name in names}
    assignments = [nickname(task, *seat) for seat in SEATS]
    assert len({name for name, _ in assignments}) == 160
    assert all(by_name[name] == category for name, category in assignments)
    assert sorted(Counter(category for _, category in assignments).values()) == [53, 53, 54]
    assert {nickname(task, role, 1)[1] for role in ROLES} == CATEGORIES
    for role in ROLES:
        counts = Counter(nickname(task, role, number)[1] for number in range(1, 33))
        assert sorted(counts.values()) == [10, 11, 11]


def test_v1_seats_survive_cache_loss_and_reordered_sparse_requests():
    _deck_v1.cache_clear()
    sparse = {(role, n): nickname(TASK, role, n)
              for role, n in (("acceptor", 32), ("executor", 2), ("lead", 1))}
    assert sparse["lead", 1] == ("桑普拉斯", "球星")
    assert sparse["acceptor", 32] == ("詹姆斯", "球星")
    assert _deck_v1.cache_info().misses == 1
    _deck_v1.cache_clear()
    reverse = {seat: nickname(TASK, *seat) for seat in reversed(SEATS)}
    assert all(reverse[seat] == pair for seat, pair in sparse.items())
    assert digest([reverse[seat] for seat in SEATS]) == "6eca27511604a53374acfc97aacc88dae84c9d99e9a18e5d033d83155f1e575f"


def test_new_task_changes_both_the_selection_and_the_assignment():
    before = [nickname(TASK, *seat) for seat in SEATS]
    after = [nickname(OTHER, *seat) for seat in SEATS]
    assert before != after and set(before) != set(after)
    assert before == [nickname(TASK, *seat) for seat in SEATS]


@pytest.mark.parametrize("task,role,number", [
    ("", "lead", 1), (" \n", "lead", 1), (None, "lead", 1),
    (TASK, "unknown", 1), (TASK, "executor ", 1), (TASK, [], 1),
    (TASK, "lead", 0), (TASK, "lead", -1), (TASK, "acceptor", 33),
    (TASK, "lead", True), (TASK, "lead", 1.0), (TASK, "lead", "1"),
])
def test_invalid_seats_cannot_alias_valid_members(task, role, number):
    with pytest.raises(ValueError):
        nickname(task, role, number)
