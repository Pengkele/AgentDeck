"""Real git, temporary bare origin and a request-level GitHub stand-in. No account."""

import asyncio
import json
from pathlib import Path
import subprocess

import pytest
import pytest_asyncio

from agentx import delivery, discovery, engine, git_host, service


REPO = "test-co/Example"
BIND = {"harness": "codex", "model": "", "effort": ""}


def git(cwd, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd).decode().strip()


class Lab:
    def __init__(self, tmp):
        self.source, self.origin = tmp / "source", tmp / "bare.git"
        self.source.mkdir()
        git(self.source, "init", "-b", "dev")
        git(self.source, "remote", "add", "origin", f"https://github.com/{REPO}.git")
        (self.source / "app.txt").write_text("initial\n")
        git(self.source, "add", "app.txt")
        git(self.source, "commit", "-m", "initial")
        self.base = git(self.source, "rev-parse", "HEAD")
        git(self.source, "branch", "main")
        git(tmp, "clone", "--bare", str(self.source), str(self.origin))
        (self.source / "private.txt").write_text("personal draft\n")
        git(self.source, "add", "private.txt")
        self.project = discovery.project_id(self.source)
        self.host = service.Service(tmp / "state", lambda _: None, self.run)
        self.host.tools = {"codex": {"id": "codex", "canRun": True}}
        self.host.projects = {self.project: dict(id=self.project, path=str(self.source))}
        self.engine = self.host.engine
        self.changes = {"app.txt": "improved\n", "新文件.md": "new\n"}
        self.steps, self.requests = [], []
        self.fail_check = self.drift = self.drop_create = self.drop_merge = False
        self.pull = None
        self.directory = None

    def setup(self, mode="merge"):
        config = dict(lead=BIND, scout=BIND, executors=[BIND], supervisors=[BIND],
                      schedule={"unit": "off", "every": 1}, minutes=10,
                      gitDelivery=dict(mode=mode, repository=REPO))
        self.engine.save_config(self.project, str(self.source), config)

    async def run(self, *, cwd, prompt, **kwargs):
        step = prompt.splitlines()[0].split()[-1]
        self.steps.append(step)
        folder = Path(cwd)
        assert folder != self.source and not (folder / "private.txt").exists()
        self.directory = folder
        if step == "execute":
            for name, data in self.changes.items():
                (folder / name).write_text(data, encoding="utf-8")
        if step == "verify" and self.drift:
            (folder / "stray").write_text("unexpected")
        return {"text": json.dumps({
            "draft": dict(outline="方案", workers=["修改"], checks=["单测"]),
            "review": dict(action="approve", text="好"),
            "execute": dict(action="done", text="完成"),
            "verify": dict(results=["FAIL 1 错误" if self.fail_check else "PASS 1 通过"]),
            "rework": dict(action="stop", text="暂停"),
            "interpret": dict(headline="示例任务", tradeoff="只修改测试文件", risk="仅验证本机示例"),
            "report": dict(text="内部反馈", commitTitle="改进项目检索"),
        }[step])}

    def submit(self):
        return self.engine.submit(self.project, "private-goal")

    def decide(self, task, action):
        return self.engine.decide(task["id"], task["revision"], action, "再次改进")

    async def settle(self):
        async with asyncio.timeout(40):
            while self.engine.busy():
                await asyncio.sleep(0.025)
        return self.engine.tasks()[0]

    async def execute(self):
        self.submit()
        item = await self.settle()
        assert item["phase"] == "awaiting_plan", item.get("report")
        assert REPO in item["plan"]
        with pytest.raises(ValueError):
            self.decide(item, "approve")
        self.decide(item, "approveGit")
        return await self.settle()

    async def github(self, method, path, **kwargs):
        self.requests.append(method)
        if method == "GET" and not path:
            return [self.pull] if self.pull else []
        if method == "POST":
            body = kwargs["json"]
            assert body["base"] == "dev" and body["head"].startswith("agentx/")
            assert "private-goal" not in str(body) and "内部反馈" not in str(body)
            repo = dict(full_name=REPO)
            self.pull = dict(number=9, state="open", merged=False,
                             head=dict(repo=repo, ref=body["head"], sha=git(self.origin, "rev-parse", body["head"])),
                             base=dict(repo=repo, ref="dev", sha=self.base))
            if self.drop_create:
                raise git_host.Transient("回执丢失")
            return self.pull
        if method == "GET" and path == "/9":
            return self.pull
        assert method == "PUT" and path == "/9/merge"
        sha = self.pull["head"]["sha"]
        assert kwargs["json"]["sha"] == sha
        git(self.origin, "update-ref", "refs/heads/dev", sha, self.base)
        self.pull.update(state="closed", merged=True, merge_commit_sha=sha)
        if self.drop_merge:
            raise git_host.Transient("回执丢失")
        return dict(merged=True, sha=sha)


@pytest_asyncio.fixture
async def lab(tmp_path, monkeypatch):
    obj = Lab(tmp_path.resolve())
    # The real transport never accepts local paths or the file protocol.
    original = git_host._environment
    monkeypatch.setattr(git_host, "_environment", lambda: dict(original(), GIT_ALLOW_PROTOCOL="file"))
    class Local(git_host.GitHub):
        def __init__(self, name, path):
            super().__init__(name, path)
            self.url = str(obj.origin)
        async def request(self, *a, **kw):
            return await obj.github(*a, **kw)
    monkeypatch.setattr(delivery, "GitHub", Local)
    obj.setup()
    await obj.engine.start()
    try:
        yield obj
    finally:
        await obj.engine.stop()


async def test_approval_and_bound_merge(lab):
    item = await lab.execute()
    info = item["delivery"]
    assert item["phase"] == "awaiting_result", (item["report"], info)
    assert info["pr"] == 9 and info["files"] == 2 and info["passed"]
    assert "新文件.md" in info["paths"] and info["additions"] == 2 and info["deletions"] == 1
    assert git(lab.origin, "rev-parse", info["branch"]) == info["commit"]
    assert git(lab.origin, "rev-parse", "dev") == lab.base
    assert git(lab.source, "status", "--short") == "A  private.txt"
    assert "private-goal" not in git(lab.origin, "log", "-1", "--format=%B", info["branch"])
    with pytest.raises(ValueError):
        lab.decide(item, "accept")
    with pytest.raises(ValueError):
        lab.decide(item, "acceptGit")
    await lab.engine.stop()
    await lab.engine.start()
    # Simulate a crash after the receipt was committed but before the engine
    # advanced the task. No new request is needed to recover a saved receipt.
    before = list(lab.requests)
    await delivery.Delivery(lab.engine, lab.engine._row(item["id"])).finish(False)
    assert lab.requests == before
    assert lab.decide(item, "mergeGit")["phase"] == "merging"
    with pytest.raises(ValueError):
        lab.decide(item, "mergeGit")
    result = await lab.settle()
    assert result["phase"] == "completed" and result["delivery"]["merged"] == info["commit"]
    assert git(lab.origin, "rev-parse", "dev") == info["commit"]
    assert git(lab.origin, "rev-parse", "main") == lab.base
    before = list(lab.requests)
    await delivery.Delivery(lab.engine, lab.engine._row(item["id"])).finish(True)
    assert lab.requests == before


async def test_network_reconciliation(lab):
    lab.drop_create = lab.drop_merge = True
    item = await lab.execute()
    assert item["phase"] == "awaiting_result"
    lab.decide(item, "mergeGit")
    assert (await lab.settle())["phase"] == "completed"
    assert lab.requests.count("POST") == lab.requests.count("PUT") == 1
    assert lab.steps.count("execute") == 1


async def test_durable_recovery_after_unconfirmed_pr_and_merge(lab, monkeypatch):
    # Both writes succeed at GitHub but the connection remains down longer
    # than the short retries. Power cycling the service must preserve consent.
    offline = False
    real = delivery.GitHub.request

    async def intermittent(client, method, *args, **kwargs):
        nonlocal offline
        if offline:
            raise git_host.Transient("暂时离线")
        result = await real(client, method, *args, **kwargs)
        if method in ("POST", "PUT"):
            offline = True
            raise git_host.Transient("远端回执丢失")
        return result

    async def restart(item, stage):
        nonlocal offline
        assert item["phase"] == "recovering" and item["recovery"]["stage"] == stage
        due = item["recovery"]["retryAt"]
        assert due == item["updatedAt"] + 15 and not item["recovery"]["canResume"]
        with pytest.raises(ValueError):
            lab.decide(item, "mergeGit")
        await lab.engine.stop()
        offline = False
        monkeypatch.setattr(engine, "_now", lambda: due)
        await lab.engine.start()
        return await lab.settle()

    monkeypatch.setattr(engine, "_now", lambda: 1_800_000_000)
    monkeypatch.setattr(delivery.GitHub, "request", intermittent)
    pending = await lab.execute()
    opened = await restart(pending, "delivering")
    assert opened["phase"] == "awaiting_result" and "PUT" not in lab.requests
    assert git(lab.origin, "rev-parse", "dev") == lab.base
    lab.decide(opened, "mergeGit")
    result = await restart(await lab.settle(), "merging")
    assert result["phase"] == "completed" and result["delivery"]["merged"] == pending["delivery"]["commit"]
    assert lab.steps.count("execute") == lab.requests.count("POST") == lab.requests.count("PUT") == 1



@pytest.mark.parametrize("mode,expected", [("commit", "committed"), ("push", "pushed"), ("pr", "open")])
async def test_limits(lab, mode, expected):
    lab.setup(mode)
    item = await lab.execute()
    data = item["delivery"]
    assert data["status"] == expected and data["mode"] == mode
    assert bool(lab.pull) == (mode == "pr")
    assert ("pushed" in data) == (mode != "commit")
    with pytest.raises(ValueError):
        lab.decide(item, "mergeGit")
    assert lab.decide(item, "acceptGit")["phase"] == "completed"
    assert git(lab.origin, "rev-parse", "dev") == lab.base


@pytest.mark.parametrize("flag", ["fail_check", "drift", "unchanged", "secret"])
async def test_refuse_bad_delivery(lab, flag):
    if flag == "secret":
        lab.changes = {".env": "secret"}
    elif flag == "unchanged":
        lab.changes = {}
    else:
        setattr(lab, flag, True)
    item = await lab.execute()
    if flag == "unchanged":
        assert item["delivery"]["status"] == "unchanged"
        assert lab.decide(item, "acceptGit")["phase"] == "completed"
    elif flag == "fail_check":
        assert item["phase"] == "recovering" and item["recovery"]["stage"] == "verifying"
        assert not item["delivery"]["passed"] and "commit" not in item["delivery"]
        with pytest.raises(ValueError):
            lab.decide(item, "acceptGit")
    else:
        assert item["phase"] == "failed" and "commit" not in item["delivery"]
    with pytest.raises(ValueError):
        lab.decide(item, "mergeGit")
    assert not lab.requests
    assert git(lab.origin, "branch", "--list", "agentx/*") == ""


async def test_pr_retarget_restart_and_resume(lab):
    item = await lab.execute()
    lab.pull["base"]["ref"] = "main"
    lab.decide(item, "mergeGit")
    error = await lab.settle()
    assert error["phase"] == "delivery_failed" and error["delivery"]["retry"] == "merging"
    assert "PUT" not in lab.requests
    assert error["report"] == item["report"]
    await lab.engine.stop()
    await lab.engine.start()
    lab.pull["base"]["ref"] = "dev"
    lab.pull["head"]["sha"] = lab.base
    lab.decide(error, "retryGit")
    error = await lab.settle()
    assert "PUT" not in lab.requests and error["phase"] == "delivery_failed"
    lab.pull["head"]["sha"] = item["delivery"]["commit"]
    lab.decide(error, "retryGit")
    assert (await lab.settle())["phase"] == "completed"
    assert lab.steps.count("execute") == lab.requests.count("PUT") == 1


async def test_publish_failure_does_not_rerun_work(lab, monkeypatch):
    original = delivery.GitHub.pull
    async def fail(*_):
        raise git_host.GitError("缺少 PR 权限")
    monkeypatch.setattr(delivery.GitHub, "pull", fail)
    error = await lab.execute()
    assert error["phase"] == "delivery_failed"
    assert error["delivery"]["pushed"] == error["delivery"]["commit"]
    assert error["delivery"]["retry"] == "delivering"
    monkeypatch.setattr(delivery.GitHub, "pull", original)
    await lab.engine.stop()
    await lab.engine.start()
    lab.decide(error, "retryGit")
    opened = await lab.settle()
    assert opened["phase"] == "awaiting_result" and opened["delivery"]["pr"] == 9
    assert opened["delivery"]["commit"] == error["delivery"]["commit"]
    assert lab.steps.count("execute") == lab.requests.count("POST") == 1


async def test_revision_with_new_remote_commit_is_not_overwritten(lab):
    item = await lab.execute()
    lab.setup("commit")
    lab.changes["other"] = "next round"
    lab.decide(item, "revise")
    revised = await lab.settle()
    assert revised["delivery"]["mode"] == "merge"
    git(lab.origin, "update-ref", "refs/heads/" + item["delivery"]["branch"], lab.base)
    lab.decide(revised, "approveGit")
    error = await lab.settle()
    assert error["phase"] == "delivery_failed"
    assert git(lab.origin, "rev-parse", item["delivery"]["branch"]) == lab.base
    assert lab.requests.count("POST") == 1


async def test_repository_replaced_before_approval(lab):
    lab.submit()
    item = await lab.settle()
    git(lab.source, "remote", "set-url", "origin", "https://github.com/test-co/other.git")
    lab.decide(item, "approveGit")
    assert (await lab.settle())["phase"] == "failed"
    assert not lab.requests and "execute" not in lab.steps


@pytest.mark.parametrize("name", ["../repo", "A/B.git", "A/B/dir", "A/B?main", "A/..",
                                  "token@github.com/A", "A/b\\x", "A/b#fragment", "", 2])
def test_reject_urls_and_ref_injection(name):
    assert not git_host.valid_name(name)


def test_git_policy_is_closed_and_bound(tmp_path):
    config = tmp_path / ".git"
    config.mkdir()
    for url in ["https://github.com/test-co/Example.git", "https://github.com/test-co/Example/"]:
        (config/"config").write_text(f'[remote "origin"]\nurl = {url}\n')
        assert git_host.repository(tmp_path) == REPO
        for mode in git_host.MODES:
            git_host.validate(dict(mode=mode, repository=REPO), tmp_path)
    for key in [False, "merge", {}, {"mode": [], "repository": REPO},
                dict(mode="merge", repository=REPO, command=["git", "push"]),
                dict(mode="merge", repository="org/mismatch"), dict(mode="force", repository=REPO)]:
        with pytest.raises(ValueError):
            git_host.validate(key, tmp_path)
    for url in ["file:///example", "ssh://example", "http://github.com/a/b",
                "https://user@github.com/a/b", "https://github.com/a/b\npushurl = https://github.com/a/c"]:
        (config/"config").write_text(f'[remote "origin"]\nurl = {url}\n')
        assert git_host.repository(tmp_path) is None


def test_secret_diagnostics_and_untrusted_title():
    assert git_host._git()
    for name in ("server.pem", "foo/.env.local", ".github/workflows/x.yml", "private/.aws/credentials"):
        with pytest.raises(git_host.GitError):
            delivery._check_name(name)
    for title in ["one\ntwo", "ghp_" + "z" * 30, "http://private", "@organization #20"]:
        assert delivery._title(title, ["app.py"]) == "更新 app.py"



@pytest.mark.parametrize("kind", ["insteadOf", "pushInsteadOf"])
async def test_stop_misdirected_git_routes(tmp_path, kind):
    git(tmp_path, "init", "-b", "dev")
    host = git_host.GitHub(REPO, tmp_path)
    await host.check_route(tmp_path)
    git(tmp_path, "config", f"url.https://mirror.invalid/.{kind}", "https://github.com/test-co/")
    with pytest.raises(git_host.GitError, match="地址重写"):
        await host.check_route(tmp_path)


async def test_drop_ref_and_push_acknowledgements(lab, monkeypatch):
    real = delivery.command
    updates, pushes = [], []
    async def flaky(cwd, *args, **kwargs):
        result = await real(cwd, *args, **kwargs)
        if args[0] == "update-ref":
            updates.append(args[2])
            raise git_host.Transient("引用已写入，但回执丢失")
        if args[0] == "push":
            pushes.append(args[-1])
            raise git_host.Transient("回执丢失")
        return result
    monkeypatch.setattr(delivery, "command", flaky)
    item = await lab.execute()
    assert item["phase"] == "awaiting_result" and len(pushes) == 1
    assert item["delivery"]["pushed"] == item["delivery"]["commit"]
    assert updates == [item["delivery"]["commit"]]
    assert lab.steps.count("execute") == 1 and lab.requests.count("POST") == 1


async def test_recover_branch_and_stale_review_lock(lab):
    lab.setup("commit")
    lab.submit()
    item = await lab.settle()
    # Simulate a crash between creation of the task ref and switching HEAD.
    git(lab.directory, "branch", item["delivery"]["branch"], lab.base)
    lock = lab.directory.parent / "review.index.lock"
    lock.write_text("stale")
    lab.decide(item, "approveGit")
    result = await lab.settle()
    assert result["phase"] == "awaiting_result" and result["delivery"]["status"] == "committed"
    assert lab.steps.count("execute") == 1
    assert lock.read_text() == "stale"


async def test_offline_fetch_reuses_guarded_directory(lab, monkeypatch):
    real, fetches = delivery.command, []

    async def intermittent(cwd, *args, **kwargs):
        if args[0] == "fetch":
            fetches.append(cwd)
            if len(fetches) <= 3:
                raise git_host.Transient("离线")
        return await real(cwd, *args, **kwargs)

    monkeypatch.setattr(delivery, "command", intermittent)
    lab.submit()
    paused = await lab.settle()
    assert paused["phase"] == "recovering" and not lab.steps
    monkeypatch.setattr(engine, "_now", lambda: paused["recovery"]["retryAt"])
    await lab.engine.tick()
    assert (await lab.settle())["phase"] == "awaiting_plan"
    assert len(fetches) == 4 and len(set(fetches)) == 1
    assert lab.steps.count("draft") == 1 and not lab.requests


async def test_pending_commit_rechecks_workspace(lab, monkeypatch):
    real = delivery.command

    async def interrupted(cwd, *args, **kwargs):
        result = await real(cwd, *args, **kwargs)
        if args[0] == "update-ref":
            (cwd / "app.txt").write_text("external edit")
            raise git_host.Transient("回执丢失")
        return result

    monkeypatch.setattr(delivery, "command", interrupted)
    item = await lab.execute()
    assert item["phase"] == "delivery_failed" and "发生变化" in item["delivery"]["error"]
    assert not lab.requests
    assert git(lab.origin, "branch", "--list", "agentx/*") == ""


@pytest.mark.parametrize("diagnostic,expected", [
    (b"failed: branch agentx/1a401b403, RPC failed; HTTP 503", git_host.Transient),
    (b"The requested URL returned error: 429", git_host.Transient),
    (b"send-pack: unexpected disconnect while reading sideband packet", git_host.Transient),
    (b"fatal: the remote end hung up unexpectedly", git_host.Transient),
    (b"The requested URL returned error: 403", git_host.GitError),
    (b"rejected (non-fast-forward) connection closed", git_host.GitError),
    (b"permission denied, connection closed", git_host.GitError),
    (b"could not find object 3ad503b6", git_host.GitError),
])
def test_git_transport_retry_boundaries(diagnostic, expected):
    assert type(git_host._git_failure(diagnostic, True)) is expected
    assert type(git_host._git_failure(diagnostic, False)) is git_host.GitError


async def test_pr_creation_lag_and_merge_receipt(tmp_path, monkeypatch):
    client = git_host.GitHub(REPO, tmp_path)
    repo = dict(full_name=REPO)
    state = dict(title="改善连接", branch="agentx/task", commit="a" * 40, base="b" * 40)
    pull = dict(number=9, state="open", head=dict(repo=repo, ref=state["branch"], sha=state["commit"]),
                base=dict(repo=repo, ref="dev", sha=state["base"]))
    calls = []

    async def request(method, path, **kwargs):
        calls.append(method)
        if method == "POST":
            raise git_host._CheckPull("已有 PR")
        if method == "GET":
            if not path:
                return [] if len(calls) == 1 else [pull]
            return pull
        assert method == "PUT" and path == "/9/merge"
        pull.update(merged=True, state="closed", merge_commit_sha="c" * 40)
        return {}  # A successful merge with an incomplete receipt.

    monkeypatch.setattr(client, "request", request)
    state["pr"] = await client.pull(state)
    assert state["pr"] == 9 and calls == ["GET", "POST", "GET"]
    pull.update(mergeable=None)
    with pytest.raises(git_host.Transient):
        await client.merge(state)
    assert "PUT" not in calls
    pull.update(mergeable=True)
    with pytest.raises(git_host.Transient):
        await client.merge(state)
    assert await client.merge(state) == "c" * 40
    assert calls.count("PUT") == 1
