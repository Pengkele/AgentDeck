"""Read user-selected project metadata from local harnesses, never scan a drive."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tomllib
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _fixed_drive(path: Path) -> bool:
    if os.name != "nt":
        return True
    import ctypes

    # Check before stat(). UNC and mapped drives can initiate network access.
    return bool(re.fullmatch(r"[A-Za-z]:", path.drive)) and (
        ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 3  # DRIVE_FIXED
    )


def _local(raw: object) -> Path | None:
    """Validate a fully qualified local directory, excluding device paths and junctions."""
    if not isinstance(raw, (str, Path)):
        return None
    value = str(raw)
    if not value or len(value) > 4096 or any(ord(ch) < 32 for ch in value):
        return None
    try:
        if value[:5].lower() == "file:":
            uri = urlsplit(value)
            if uri.netloc or uri.query or uri.fragment:
                return None
            value = unquote(uri.path, errors="strict")
            if os.name == "nt" and re.match(r"^/[A-Za-z]:/", value):
                value = value[1:]
        if os.name == "nt":
            value = value.replace("/", "\\")
            if re.match(r"^\\\\\?\\[a-zA-Z]:\\", value):
                value = value[4:]
            if value.startswith("\\") or os.path.isreserved(value):
                return None
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts or not _fixed_drive(path):
            return None
        # Check ancestry from the root first so an alias cannot redirect discovery
        # or a subsequent run into a remote share or a different workspace.
        for node in (*reversed(path.parents), path):
            st = node.lstat()
            if not stat.S_ISDIR(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
                return None
        resolved = path.resolve(strict=True)
        return resolved if _fixed_drive(resolved) else None
    except (OSError, ValueError, OverflowError):
        return None


def project_path(raw: object, home: Path | None = None) -> Path | None:
    """Canonical project directory for discovery and last-moment launch checks.

    Callers must also match the resolved path to an existing discovered project.
    Never accept a client-provided directory as authority to run a job.
    """
    path = _local(raw)
    if not path or path.parent == path:
        return None
    home = home or Path.home()
    if path == home or path in home.parents or path == home / "AppData":
        return None
    excluded = {
        ".codex", ".claude", ".gemini", ".agentx", ".ssh", ".aws", ".gnupg",
        ".git", ".azure", ".kube", ".cache", "__pycache__", "node_modules",
        ".venv", ".scratch", "cmakefiles", ".pytest_cache", ".tox", "site-packages",
    }
    if any(part.casefold() in excluded for part in path.parts):
        return None
    for var in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "AGENTX_HOME"):
        if (data := os.getenv(var)) and path.is_relative_to(data):
            return None
    if os.name == "nt":
        if path.is_relative_to(Path(os.getenv("LOCALAPPDATA") or home / "AppData/Local") / "AgentX"):
            return None
        if path.parts[1].casefold() in {
            "windows", "program files", "program files (x86)", "programdata",
            "system volume information", "$recycle.bin",
        }:
            return None
        if path.parts[1].casefold() == "users" and len(path.parts) <= 3:
            return None
    return path


def project_id(path: Path) -> str:
    """Bind approvals to both the canonical location and its directory identity."""
    info = path.stat()
    identity = f"{info.st_dev}:{info.st_ino}:{os.path.normcase(str(path))}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _stamp(value: object) -> int:
    try:
        if isinstance(value, str) and not value.isdecimal():
            value = datetime.fromisoformat(value).timestamp()
        ts = int(value)
        if ts > 100_000_000_000:
            ts //= 1000
        return ts if 0 < ts < 100_000_000_000 else 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def _dict(obj: object) -> dict:
    return obj if isinstance(obj, dict) else {}


def _list(obj: object) -> list:
    return obj if isinstance(obj, list) else []


def _json(raw: object) -> object:
    try:
        return json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None


def _config(file: Path) -> dict:
    try:
        if file.is_symlink() or file.stat().st_size > 16 * 1024**2:
            return {}
        raw = file.read_text(encoding="utf-8-sig")
        return _dict(tomllib.loads(raw) if file.suffix == ".toml" else _json(raw))
    except (OSError, ValueError, RecursionError):
        return {}


def _rows(file: Path, query: str) -> list[tuple]:
    try:
        if file.is_symlink() or not file.is_file():
            return []
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            return db.execute(query).fetchmany(4096)
    except (OSError, ValueError, sqlite3.Error):
        # A database may be locked, migrating or replaced by a newer schema.
        return []


def _tail(file: Path, size: int = 1024**2) -> list[bytes]:
    try:
        if file.is_symlink() or not file.is_file():
            return []
        with file.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            start = max(0, end - size)
            stream.seek(start)
            lines = stream.read(size).splitlines()
            return lines[int(start > 0):]
    except OSError:
        return []


def _state_db(root: Path) -> Path | None:
    versions = {int(match[1]): p for p in root.glob("state_*.sqlite")
                if (match := re.fullmatch(r"state_(\d+)\.sqlite", p.name))}
    return versions[max(versions)] if versions else None


def _desktop(state: dict):
    projects = state.get("local-projects")
    for item in (_dict(projects).values() if isinstance(projects, dict) else _list(projects)):
        for path in _list(_dict(item).get("rootPaths")):
            yield path, item.get("updatedAt")
    for path in _list(state.get("electron-saved-workspace-roots")):
        yield path, 0


def _codex(root: Path):
    entries = list(_desktop(_config(root / ".codex-global-state.json")))
    for key, raw in _rows(root / ".codex-global-state.sqlite",
                          "SELECT key,value FROM settings WHERE key IN "
                          "('local-projects','electron-saved-workspace-roots')"):
        entries.extend(_desktop({key: _json(raw)}))
    trusted = _dict(_config(root / "config.toml").get("projects"))
    for path, info in trusted.items():
        if _dict(info).get("trust_level") == "trusted":
            entries.append((path, 0))
    db = _state_db(root)

    def key_for(raw):
        return os.path.normcase(os.path.normpath(raw.removeprefix("\\\\?\\")))

    blocked = {key_for(p) for p, info in trusted.items()
               if _dict(info).get("trust_level") == "untrusted"}
    if db:
        entries.extend(_rows(db, "SELECT path,0 FROM project_roots"))
        known = {key_for(p) for p, _ in entries if isinstance(p, str)}
        # Thread CWD also covers temporary, projectless and automated sessions.
        # Update recency for selected roots and include interactive Git checkouts.
        for path, stamp in _rows(db, "SELECT cwd,MAX(updated_at) FROM threads "
                                  "WHERE archived=0 AND source IN ('cli','vscode','desktop','appServer') "
                                  "GROUP BY cwd ORDER BY 2 DESC"):
            if not isinstance(path, str):
                continue
            if key_for(path) in known or ((p := _local(path)) and (p / ".git").exists(follow_symlinks=False)):
                entries.append((path, stamp))
    for path, stamp in entries:
        if isinstance(path, str) and key_for(path) not in blocked:
            yield path, stamp


def _claude(home: Path, root: Path | None):
    config = (root and _config(root / ".claude.json")) or _config(home / ".claude.json")
    projects = _dict(config.get("projects"))
    blocked = {os.path.normcase(path) for path, info in projects.items()
               if _dict(info).get("hasTrustDialogAccepted") is False}
    for path, info in projects.items():
        if _dict(info).get("hasTrustDialogAccepted") is True:
            yield path, info.get("lastStartTime")
    if not root:
        return
    for line in _tail(root / "history.jsonl"):
        event = _dict(_json(line))
        path = event.get("project")
        if isinstance(path, str) and os.path.normcase(path) not in blocked:
            yield path, event.get("timestamp")


def _agy(root: Path):
    for path in _list(_config(root / "settings.json").get("trustedWorkspaces")):
        yield path, 0
    db = root / "conversation_summaries.db"
    columns = {row[1] for row in _rows(db, "PRAGMA table_info(conversation_summaries)")}
    query = "SELECT workspace_uris,last_modified_time FROM conversation_summaries "
    if "nesting_depth" in columns:
        query += "WHERE nesting_depth=0 OR nesting_depth IS NULL "
    for raw, stamp in _rows(db, query + "ORDER BY last_modified_time DESC"):
        for path in _list(_json(raw)):
            yield path, stamp
    for line in _tail(root / "history.jsonl"):
        event = _dict(_json(line))
        yield event.get("workspace"), event.get("timestamp")


def _root(home: Path, name: str) -> Path | None:
    var = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}.get(name)
    default = home / ("." + name)
    return _local((os.getenv(var) or default) if var else default)


def discover(home: Path | None = None) -> list[dict]:
    """Merge local CLI and desktop projects by a stable, normalized path."""
    home = home or Path.home()
    projects: dict[str, dict] = {}
    paths: dict[str, Path | None] = {}

    def collect(harness: str, entries):
        for raw, stamp in entries:
            if not isinstance(raw, str):
                continue
            if raw not in paths:
                paths[raw] = project_path(raw, home)
            path = paths[raw]
            if path is None:
                continue
            if path.is_relative_to(home / "AppData") or (
                os.name == "nt" and path.parts[1].casefold() in {"tmp", "temp"}
            ):
                continue
            key = os.path.normcase(str(path))
            if key not in projects:
                try:
                    identity = project_id(path)
                except OSError:
                    continue
                projects[key] = {
                    "id": identity,
                    "name": path.name, "path": str(path), "harnesses": [], "updatedAt": 0,
                }
            item = projects[key]
            if harness not in item["harnesses"]:
                item["harnesses"].append(harness)
            item["updatedAt"] = max(item["updatedAt"], _stamp(stamp))

    if root := _root(home, "codex"):
        collect("codex", _codex(root))
    collect("claude", _claude(home, _root(home, "claude")))
    if gemini := _root(home, "gemini"):
        for name in ("antigravity-cli", "antigravity"):
            if root := _local(gemini / name):
                collect("agy", _agy(root))
    return sorted(projects.values(), key=lambda p: (-p["updatedAt"], p["name"].casefold(), p["id"]))
