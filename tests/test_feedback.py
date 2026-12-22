from copy import deepcopy

import pytest

from agentx.feedback import evidence_summary


def evidence(lengths, failed):
    rows = []
    for i, length in enumerate(lengths):
        row, check = divmod(i, 12)
        if check == 0:
            rows.append([])
        status = "FAIL" if i in failed else "PASS"
        marker = f"{status} {check + 1} 核验人{row + 1}，"
        rows[-1].append((marker + "据" * length)[:length])
    return rows


def summarize(rows):
    original = deepcopy(rows)
    result = evidence_summary(rows)
    assert rows == original
    assert [len(row) for row in result] == [len(row) for row in rows]
    count = sum(map(len, rows))
    legacy = max(64, 24000 // count)
    for before, after in zip(rows, result, strict=True):
        for item, shown in zip(before, after, strict=True):
            assert shown == item or (len(shown) < len(item) and shown == item[:len(shown) - 1] + "…")
            assert shown.split(" ", 2)[:2] == item.split(" ", 2)[:2]
            if item.startswith("FAIL "):
                assert shown.startswith(item[:legacy])
            else:
                assert len(shown) >= min(len(item), 24)
    return result


def total(rows):
    return sum(len(item) for row in rows for item in row)


@pytest.mark.parametrize("rows", [[], [[], []], [["FAIL 1 原样…"], [], ["PASS 1 证据"]]])
def test_no_truncation_of_small_or_empty_rows(rows):
    assert evidence_summary(rows) == rows


@pytest.mark.parametrize("difference", [-1, 0, 1])
def test_budget_boundary_counts_chinese_ellipsis(difference):
    rows = evidence([600, 200 + difference] + [400] * 58, {1})
    assert total(rows) == 24000 + difference
    result = summarize(rows)
    if difference <= 0:
        assert result == rows
    else:
        assert total(result) == 24000
        assert result[0][0] == rows[0][0][:598] + "…"
        assert result[0][1:] == rows[0][1:] and result[1:] == rows[1:]


@pytest.mark.parametrize(("people", "old_visible"), [(5, 400), (64, 64)])
def test_lone_failure_is_complete_even_at_end_of_maximum_team(people, old_visible):
    count = people * 12
    rows = evidence([600] * count, {count - 1})
    result = summarize(rows)
    assert max(64, 24000 // count) == old_visible
    assert result[-1][-1] == rows[-1][-1] and len(result[-1][-1]) == 600
    assert total(result) == 24000
    passes = [len(item) for row in result for item in row if item.startswith("PASS ")]
    assert max(passes) - min(passes) <= 1


@pytest.mark.parametrize(("people", "visible", "budget"), [(5, 400, 24060), (64, 64, 49920)])
def test_all_failures_only_exceed_budget_by_required_prefixes(people, visible, budget):
    count = people * 12
    rows = evidence([600] * count, range(count))
    result = summarize(rows)
    assert total(result) == budget
    for before, after in zip(rows, result, strict=True):
        assert after == [item[:visible] + "…" for item in before]


def test_short_failures_release_their_shares_before_passes_grow():
    rows = evidence([15, 403] + [600] * 54 + [14, 24, 600, 600], range(56))
    result = summarize(rows)
    assert total(result) == 24000
    assert result[0][:2] == rows[0][:2]
    assert result[-1][-4:-2] == rows[-1][-4:-2]
    assert [len(item) for item in result[-1][-4:]] == [14, 24, 24, 24]
    failures = [len(item) for row in result for item in row if item.startswith("FAIL ")][2:]
    assert set(failures) == {435, 436}


def test_all_passes_redistribute_spare_characters_without_reordering():
    rows = evidence([12, 25, 50] + [600] * 765, set())
    result = summarize(rows)
    assert result == evidence_summary(rows) and total(result) == 24000
    assert result[0][:2] == rows[0][:2]
    widths = [len(item) for row in result for item in row][2:]
    assert set(widths) == {31, 32}


@pytest.mark.parametrize(("failures", "length"), [(135, 24000), (136, 24008)])
def test_mixed_floor_overflows_only_when_necessary(failures, length):
    rows = evidence([600] * 768, range(failures))
    result = summarize(rows)
    assert total(result) == length
    assert all(len(item) == 24 for row in result for item in row if item.startswith("PASS "))


def test_exact_legacy_width_plus_one_keeps_the_last_real_character():
    rows = evidence([64, 65, 66] + [600] * 765, range(768))
    result = summarize(rows)
    assert result[0][:2] == rows[0][:2]
    assert result[0][2] == rows[0][2][:64] + "…"
    assert total(result) == 49919
