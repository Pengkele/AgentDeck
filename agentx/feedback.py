"""Bound verification evidence for lead prompts. Verdicts use the original rows."""


_BUDGET = 24_000
_PASS_RESERVE = 24


def _fill(items, widths, group, remaining):
    """Split spare characters evenly, recycling short entries' unused shares."""
    while remaining > 0:
        group = [i for i in group if widths[i] < len(items[i])]
        if not group:
            break
        # Give a final uneven share to entries in their original order.
        share = max(1, remaining // len(group))
        for i in group:
            extra = min(share, len(items[i]) - widths[i])
            widths[i] += extra
            remaining -= extra
            if not remaining:
                return 0
    return remaining


def _excerpt(item, width):
    return item if len(item) <= width else item[:width - 1] + "…"


def evidence_summary(reviews):
    """Preserve verifier/criterion order and every failure's legacy visible prefix."""
    items = [item for row in reviews for item in row]
    if sum(map(len, items)) <= _BUDGET:
        return [list(row) for row in reviews]

    # The old cutoff appended an ellipsis *after* the limit. Reserve that
    # character too, even when the combined minimum exceeds the normal budget.
    legacy = max(64, _BUDGET // len(items))
    failures, passes, widths = [], [], []
    for i, item in enumerate(items):
        if item.startswith("PASS "):
            passes.append(i)
            widths.append(min(len(item), _PASS_RESERVE))
        else:
            failures.append(i)
            widths.append(min(len(item), legacy + 1))

    remaining = _BUDGET - sum(widths)
    remaining = _fill(items, widths, failures, remaining)
    _fill(items, widths, passes, remaining)
    sizes = iter(widths)
    return [[_excerpt(item, next(sizes)) for item in row] for row in reviews]
