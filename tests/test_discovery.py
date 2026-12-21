"""All harness stores here are local synthetic fixtures, never developer history."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

import pytest

from agentx import discovery


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "AGENTX_HOME"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "home"
    path.mkdir()
    return path


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_merge_desktop_cli_and_escaped_file_uris(home):
    project = home / "空间 #1"
    project.mkdir()
    root = home / ".codex"
    codex_path = str(project)
    if os.name == "nt":
        codex_path = "\\\\?\\" + codex_path
    state = {"local-projects": {"id": {"rootPaths": [codex_path], "updatedAt": 1700000000000}}}
    write(root / ".codex-global-state.json", state)
    write(home / ".claude.json", {"projects": {str(project): {"hasTrustDialogAccepted": True}}})
    agy = home / ".gemini/antigravity"
    agy.mkdir(parents=True)
    with closing(sqlite3.connect(agy / "conversation_summaries.db")) as db:
        db.execute("CREATE TABLE conversation_summaries(workspace_uris,last_modified_time,nesting_depth)")
        db.execute("INSERT INTO conversation_summaries VALUES(?,?,?)",
                   (json.dumps([project.as_uri()]), "2025-01-01T00:00:00.123Z", 0))
        db.execute("INSERT INTO conversation_summaries VALUES(?,?,?)",
                   (json.dumps([project.as_uri()]), "2026-01-01T00:00:00Z", 1))
        db.commit()
    assert discovery.discover(home) == [{
        "id": discovery.project_id(project.resolve()), "name": project.name,
        "path": str(project.resolve()), "harnesses": ["codex", "claude", "agy"],
        "updatedAt": 1735689600,
    }]


def test_only_selected_trusted_or_interactive_git_roots(home):
    root = home / ".codex"
    root.mkdir()
    selected, trusted, blocked, git, generated, unknown = [home / name for name in
                                                           ("A", "B", "C", "D", "E", "F")]
    for p in [selected, trusted, blocked, git, generated, unknown]:
        p.mkdir()
    for p in [blocked, git, generated]:
        (p / ".git").mkdir()
    (root / "config.toml").write_text(
        f'[projects.{json.dumps(str(trusted))}]\ntrust_level="trusted"\n'
        f'[projects.{json.dumps(str(blocked))}]\ntrust_level="untrusted"\n', encoding="utf-8",
    )
    with closing(sqlite3.connect(root / "state_10.sqlite")) as db:
        db.execute("CREATE TABLE project_roots(path)")
        db.execute("INSERT INTO project_roots VALUES(?)", (str(selected),))
        db.execute("CREATE TABLE threads(cwd, source, updated_at, archived)")
        db.executemany("INSERT INTO threads VALUES(?,?,?,0)", [
            (str(trusted), "cli", 110), (str(git), "vscode", 120),
            (str(blocked), "cli", 130), (str(generated), "exec", 140),
            (str(unknown), "cli", 150),
        ])
        db.commit()
    (root / "state_9.sqlite").write_text("bad")
    assert [(p["name"], p["updatedAt"]) for p in discovery.discover(home)] == [
        ("D", 120), ("B", 110), ("A", 0),
    ]


def test_agy_trusted_workspaces_and_bounded_history(home):
    root = home / ".gemini/antigravity-cli"
    project, second = home / "tools", home / "project"
    project.mkdir()
    second.mkdir()
    write(root / "settings.json", {"trustedWorkspaces": [str(project), None, 4]})
    write(root / "history.jsonl", {"workspace": str(second), "timestamp": 1740000000000,
                                    "display": "PRIVATE_HISTORY"})
    with (root / "history.jsonl").open("a", encoding="utf-8") as file:
        file.write("\n{}\n{")
    write(home / ".claude/history.jsonl", {"project": str(second), "timestamp": 1700000000000})
    rows = discovery.discover(home)
    assert [row["harnesses"] for row in rows] == [["claude", "agy"], ["agy"]]
    assert rows[0]["updatedAt"] == 1740000000
    assert "PRIVATE_HISTORY" not in json.dumps(rows)


def test_aliases_devices_and_unavailable_roots_fail_closed(home, monkeypatch):
    child = home / "child"
    child.mkdir()
    sub = child / "file"
    sub.touch()
    for raw in (None, {}, "", "child", "file://remote/share", "https://example.org",
                "\\\\server\\share\\project", "\\\\?\\UNC\\host\\share", "\\\\.\\C:\\",
                home, home.parent, home.anchor, home / "missing", child / ".." / "child", sub):
        assert discovery.project_path(raw, home) is None
    if os.name == "nt":
        assert discovery.project_path("\\\\?\\" + str(child), home) == child
    monkeypatch.setattr(discovery, "_fixed_drive", lambda _: False)
    assert discovery.project_path(child, home) is None


def test_user_data_caches_and_malformed_config(home):
    paths = [home / rel for rel in (".codex/cache", ".gemini/tmp", ".ssh",
                                    "AppData/Local/AgentX", "repo/.git", "node_modules/test")]
    for path in paths:
        path.mkdir(parents=True)
    (home / ".codex/config.toml").write_text("bogus(")
    (home / ".codex/state_1.sqlite").write_text("not a db")
    write(home / ".codex/.codex-global-state.json", {
        "electron-saved-workspace-roots": [str(p) for p in paths] + [None, ["bad"], 1],
    })
    write(home / ".claude.json", {"projects": {"unknown": [], "name": {}}})
    write(home / ".claude/history.jsonl", {"project": {}, "display": "private"})
    assert not discovery.discover(home)


def test_directory_replacement_invalidates_identity(home):
    project = home / "sample"
    project.mkdir()
    before = discovery.project_id(project)
    (project / "new_file").touch()
    assert before == discovery.project_id(project)
    project.rename(home / "old")
    project.mkdir()
    assert discovery.project_id(project) != before


def test_symlink_project_is_not_accepted(home):
    project = home / "project"
    project.mkdir()
    alias = home / "alias"
    try:
        alias.symlink_to(project, target_is_directory=True)
    except OSError:
        pytest.skip("No permission to create symlinks")
    assert discovery.project_path(alias, home) is None


def test_custom_config_homes(home, monkeypatch):
    project = home / "project"
    project.mkdir()
    codex, claude = home / "cx", home / "cc"
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    write(codex / ".codex-global-state.json", {"local-projects": [{"rootPaths": [str(project)]}]})
    write(claude / ".claude.json", {"projects": {str(project): {"hasTrustDialogAccepted": True}}})
    assert discovery.discover(home)[0]["harnesses"] == ["codex", "claude"]
    assert discovery.project_path(codex, home) is None
    assert discovery.project_path(claude, home) is None
