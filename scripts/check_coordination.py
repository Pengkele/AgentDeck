"""Offline paired check. Run python -m scripts.check_coordination with f766819 in local Git.

Only the CLI is scripted. Measures coordination and prompt size, not model quality.
Each run has its own in-memory SQLite database and empty work directory. No installed service is used.
"""

import asyncio
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from agentx import engine


BASE = "f766819fe41d9bf6463cecd64801b1789ce3b8ab"
# Leads, scouts, supervisors, executors, acceptors. Single/five count verifiers.
CASES = {
    "single": (1, 1, 1, 1, 0),
    "five": (3, 4, 3, 2, 2),
    "maximum": (32, 32, 32, 32, 32),
    "conflict": (2, 3, 2, 1, 1),
    "mixed": (2, 2, 2, 3, 1),
}
STAGES = ("survey", "review", "verify")


def baseline(root):
    # Separate package, including the old parser, exception types and scheduling.
    package = root / "agentx_f766819"
    package.mkdir()
    for name in ("__init__", "engine", "prompts", "team_progress", "handoff", "availability", "nicknames"):
        blob = subprocess.check_output(["git", "cat-file", "blob", f"{BASE}:agentx/{name}.py"], cwd=ROOT)
        (package / f"{name}.py").write_bytes(blob)
    sys.path.insert(0, str(root))
    try:
        from agentx_f766819 import engine as old
        return old
    finally:
        sys.path.pop(0)


def configuration(case):
    def group(role, count):
        result = []
        for n in range(1, count + 1):
            key = f"{role}-{n}"
            custom = case == "conflict" or (case == "maximum" and n % 4 == 0) or (case == "mixed" and n == 2)
            tool = ("codex", "claude", "agy")[(n - 1) % 3]
            result.append(dict(harness=tool, model=key, effort="", title=key,
                               instructions=f"【职责{key}】" if custom else ""))
        return result

    leads, scouts, supervisors, workers, acceptors = CASES[case]
    lead, *others = group("lead", leads)
    scout, *extra = group("scout", scouts)
    return dict(minutes=5, schedule=dict(unit="hour", every=1), lead=lead, coLeads=others,
                scout=scout, additionalScouts=extra, supervisors=group("supervisor", supervisors),
                executors=group("executor", workers), acceptors=group("acceptor", acceptors))


def fraction(hits, total):
    return dict(hits=hits, total=total, rate=hits / total if total else None)


class Probe:
    def __init__(self, module, case, config):
        self.module, self.case = module, case
        self.trace = []
        self.counts = Counter()
        self.chars = self.duty_leaks = self.conclusion_leaks = 0
        self.focus = {step: set() for step in STAGES}
        self.focus_calls = Counter()
        self.expected = {"candidateSources": [], "objectionSources": []}
        self.sources = {}
        self.usage = []
        self.actors = []
        self.capabilities = None
        self.failure = None
        self.excerpt = None
        self.summary_chars = None
        roster = module.team_progress.roster(config)

        def seats(role):
            return [(role, i) for i in range(1, len(roster[role]) + 1)]

        self.seats = dict(survey=seats("scout"), screen=seats("lead") + seats("supervisor"),
                          review=seats("lead")[1:] + seats("supervisor"),
                          verify=seats("supervisor") + seats("acceptor"))

    def observe(self, step, seat, prompt, data):
        self.chars += len(prompt)
        if step in self.focus and data.get("focus"):
            self.focus_calls[step] += 1
            self.focus[step].add(data["focus"])
        for role, n in self.seats.get(step, []):
            if (role, n) != seat:
                self.duty_leaks += f"【职责{role}-{n}】" in prompt
                self.conclusion_leaks += f"【{step}结论{role}-{n}】" in prompt
        if step != "rework":
            assert "executorCapabilities" not in data
        if step == "review":
            assert "objections" not in data and "objectionSources" not in data
            if self.case == "conflict" and self.counts["draft"] == 2:
                own = "删除接口" if seat == ("supervisor", 2) else "保留接口"
                other = "保留接口" if own == "删除接口" else "删除接口"
                self.conclusion_leaks += other in prompt
                if self.module is engine:
                    assert data.get("previousObjection") == own
        if step == "synthesize" or (step == "draft" and data["objections"]):
            key = "candidateSources" if step == "synthesize" else "objectionSources"
            actual = data.get(key, [])
            expected = self.expected[key]
            assert not actual or len(actual) == len(expected)
            hits = sum(item == target and bool(item.get("focus")) for item, target in zip(actual, expected))
            self.sources[key] = fraction(hits, len(expected))

    async def __call__(self, *, role, binding, prompt, **unused):
        step = prompt.splitlines()[0].split()[-1]
        data = json.loads(prompt.rsplit("\n", 1)[1])
        number = data["number"]
        actor = int(binding["model"].split("-")[-1])
        assert actor == data.get("handoff", {}).get("acting", number)
        self.trace.append((step, role, number, actor, binding["harness"]))
        self.counts[step] += 1
        self.observe(step, (role, number), prompt, data)
        # Known, partially reported, and wholly unknown simulated telemetry.
        tokens = None if self.case == "single" or binding["harness"] == "agy" else 10
        self.usage.append(tokens)
        if self.case == "mixed" and actor == 1 and (step, role) in {
            ("survey", "scout"), ("review", "supervisor"), ("execute", "executor"),
        }:
            raise self.module.Unavailable("quota", tokens=tokens)
        source = dict(role=role, number=number, actor=actor, focus=data.get("focus"))
        marker = f"【{step}结论{role}-{number}】"
        if step == "survey":
            self.expected["candidateSources"].append(source)
            answer = "SUGGEST " + marker
        elif step == "synthesize":
            answer = "SUGGEST 检查导出兼容性"
        elif step == "screen":
            answer = "APPROVE " + marker
        elif step == "draft":
            answer = dict(outline="兼容导出", workers=[f"分区{i + 1}" for i in range(data["workerCount"])],
                          checks=[f"标准{i + 1}" for i in range(12)])
        elif step == "review":
            if self.counts["draft"] == 1 and self.case in ("conflict", "mixed"):
                self.expected["objectionSources"].append(source)
                if self.case == "conflict":
                    marker = "删除接口" if (role, number) == ("supervisor", 2) else "保留接口"
                answer = "REVISE " + marker
            else:
                answer = "APPROVE " + marker
        elif step == "execute":
            self.actors.append(actor)
            answer = "DONE 已调整导出"
        elif step == "verify":
            rows = [f"PASS {i} {marker}".ljust(600, "证") for i in range(1, 13)]
            if (role, number) == self.seats["verify"][-1] and not self.counts["rework"]:
                self.failure = rows[-1] = f"FAIL 12 {marker}".ljust(600, "偏")
            answer = dict(results=rows)
        elif step == "rework":
            evidence = data["evidence"]
            self.summary_chars = sum(len(item) for row in evidence for item in row)
            self.excerpt = evidence[-1][-1]
            self.capabilities = data.get("executorCapabilities")
            answer = "RETRY 1 第12项修复导出后比对文件"
        else:
            assert step == "report"
            answer = "已复测"
        return dict(text=answer if isinstance(answer, str) else json.dumps(answer), tokens=tokens)

    def results(self, task):
        known = [u for u in self.usage if u is not None]
        assert task.get("tokens") == (sum(known) if known else None)
        assert self.counts["rework"] == 1 and self.counts["verify"] == len(self.seats["verify"]) * 2
        assert self.failure and self.failure.startswith(self.excerpt.removesuffix("…"))
        assert self.actors[-1] == self.actors[0]
        if self.case in ("conflict", "mixed"):
            assert self.sources["objectionSources"]["total"] == 3
        if self.case == "mixed":
            assert self.actors == [2, 2, 3, 2]
        if self.module is engine:
            assert not self.duty_leaks and not self.conclusion_leaks
            assert all(self.focus_calls[s] == self.counts[s] for s in STAGES)
            assert all(metric["rate"] == 1 for metric in self.sources.values())
            assert self.failure == self.excerpt and self.summary_chars <= 24000
            assert [r["actor"] for r in self.capabilities] == self.actors[:-1]
        return dict(calls=len(self.trace), steps=self.counts, promptChars=self.chars,
                    focus={s: dict(**fraction(self.focus_calls[s], self.counts[s]),
                                   directions=sorted(self.focus[s])) for s in STAGES},
                    peerDutyLeaks=self.duty_leaks, peerConclusionLeaks=self.conclusion_leaks,
                    sources=self.sources, failure=fraction(int(self.excerpt == self.failure), 1),
                    visibleFailureChars=len(self.excerpt.removesuffix("…")), summaryChars=self.summary_chars,
                    executorActors=self.actors, reworkCapabilities=self.capabilities,
                    reportedTokens=task.get("tokens"), unknownCalls=len(self.usage) - len(known))


async def run(module, case, path):
    work = path / "work"
    work.mkdir(parents=True)
    config = configuration(case)
    probe = Probe(module, case, config)
    service = module.Engine(Path(":memory:"), probe)

    async def settle(phase):
        async with asyncio.timeout(60):
            while service.busy():
                await asyncio.sleep(0)
        task, = service.tasks()
        assert task["phase"] == phase, (case, task["phase"], task["report"][:120])
        return task

    try:
        await service.start()
        service.save_config("offline", str(work), config)
        # Make just this throwaway project's survey due without patching the clock.
        with service._db:
            service._db.execute("UPDATE ax_projects SET due=0 WHERE id='offline'")
        await service.tick()
        plan = await settle("awaiting_plan")
        assert not probe.counts["execute"]
        service.decide(plan["id"], plan["revision"], "approve")
        result = await settle("awaiting_result")
        assert result["report"].startswith("验收通过")
        return probe.trace, probe.results(result)
    finally:
        await service.stop()


async def main():
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    cases = {}
    with TemporaryDirectory(prefix="coord-check-", dir=scratch) as directory:
        root = Path(directory)
        old = baseline(root)
        for case in CASES:
            before, original = await run(old, case, root / case / "baseline")
            after, current = await run(engine, case, root / case / "current")
            assert before == after, f"{case}: dispatch changed"
            if case in ("five", "maximum"):
                assert original["visibleFailureChars"] == (400 if case == "five" else 64)
            cases[case] = dict(baseline=original, current=current)
    print(json.dumps(dict(baselineCommit=BASE, simulated=True, cases=cases), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
