"""Prompt isolation and attribution for one frozen round. No scheduling or voting."""


_SURVEY = ("项目价值与需求", "实现路径与可行性", "效率与成本", "风险与回退")
_CHECK = ("正确性与需求覆盖", "兼容性与回退", "测试与证据", "权限与范围", "效率与成本")

# Independent calls only receive the inputs of their own stage. In particular,
# never forward votes, source lists or a previous attempt's private objection.
_INPUTS = {
    "survey": ("recent",),
    "screen": ("idea",),
    "review": ("workerCount", "executors", "budgetMinutes", "priorRound", "draft"),
    "verify": ("approved", "work", "checkNumbers"),
}


def _focuses(members, seats, topics):
    result = {}
    for index, (role, number) in enumerate(seats):
        if members[role][number - 1].get("instructions", "").strip():
            focus = "自定义职责"
        elif len(seats) == 1:
            focus = "综合检查（" + "、".join(topics) + "）"
        else:
            focus = topics[index % len(topics)]
        result[role, number] = focus
    return result


class Coordination:
    """Index directions by assigned duty, independently of who serves it."""

    def __init__(self, members, roster, reviewers, verifiers):
        self._members = members
        self._roster = roster
        scouts = [("scout", n) for n in range(1, len(members["scout"]) + 1)]
        self._stages = {
            "survey": _focuses(members, scouts, _SURVEY),
            "screen": dict.fromkeys([("lead", 1), *reviewers]),
            "review": _focuses(members, reviewers, _CHECK),
            "verify": _focuses(members, verifiers, _CHECK),
        }

    def context(self, step, role, number, actor, context, previous=None):
        """Build prompt kwargs (except goal) afresh for each invocation attempt."""
        duty = self._members[role][number - 1]
        if step == "interpret":
            # Only bounded decision material. No roster, handoff history, credentials or tool log.
            return dict(context, role=role, number=number, team={},
                        title=duty.get("title", ""), instructions=duty.get("instructions", ""))
        team = self._roster
        if step in _INPUTS:
            seats = self._stages[step]
            peers = seats.keys() - {(role, number)}
            team = {
                group: [dict(member, instructions="") if (group, n) in peers else member.copy()
                        for n, member in enumerate(entries, 1)]
                for group, entries in team.items()
            }
            context = {key: context[key] for key in (*_INPUTS[step], "handoff", "formatRetry") if key in context}
            if focus := seats[role, number]:
                context["focus"] = focus
            if step == "review" and previous:
                if objection := previous.get((role, number, actor)):
                    context["previousObjection"] = objection
        return dict(context, role=role, number=number, team=team,
                    title=duty.get("title", ""), instructions=duty.get("instructions", ""))

    def _source(self, step, role, number, coverage):
        return dict(role=role, number=number, actor=coverage.get((role, number, step), number),
                    focus=self._stages[step][role, number])

    def candidates(self, surveys, coverage):
        """Return the existing candidate array and parallel metadata for synthesis."""
        candidates, sources = [], []
        for (role, number), result in zip(self._stages["survey"], surveys, strict=True):
            if result["action"] == "suggest":
                candidates.append(dict(scout=number, text=result["text"]))
                sources.append(self._source("survey", role, number, coverage))
        return candidates, sources

    def objections(self, votes, coverage):
        """Return draft texts, parallel sources and a new private index for the next review."""
        objections, sources, previous = [], [], {}
        for (role, number), vote in zip(self._stages["review"], votes, strict=True):
            if vote["action"] == "approve":
                continue
            source = self._source("review", role, number, coverage)
            text = vote["text"]
            # Keep the draft's original bound. Only the same reviewer on the
            # same duty can see the full objection on their next attempt.
            limit = 28000 // len(votes)
            objections.append(text if len(text) <= limit else text[:limit] + "…")
            sources.append(source)
            previous[role, number, source["actor"]] = text
        return objections, sources, previous
