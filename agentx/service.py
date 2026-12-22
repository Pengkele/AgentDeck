"""AgentX HTTPS control plane. The only executable work is a stored, approved task."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
from pathlib import Path
import re
import sys
import time

from aiohttp import web

from . import PROTOCOL, __version__, discovery, git_host, harness, network, updates, usage, windows
from .availability import Unavailable
from .engine import Engine
from .harness_discovery import valid_effort, valid_model
from .identity import Identity
from .nicknames import costume, nickname
from .remote import Remote


def error(message, status):
    return web.json_response({"error": message}, status=status)


async def body(request):
    if request.content_type != "application/json":
        raise ValueError("需要 JSON")
    if request.method == "PUT" and request.match_info.get("project"):
        # Only a roster of 160 long, multibyte role descriptions needs this.
        request = request.clone(client_max_size=2 * 1024 * 1024)
    try:
        value = await request.json()
        if not isinstance(value, dict):
            raise ValueError()
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("请求格式有误") from None
    return value


EXTRA_GROUPS = {"coLeads", "additionalScouts", "acceptors"}


def validate_team(config, tools, previous=None):
    def check(member):
        required = {"harness", "model", "effort"}
        if (not isinstance(member, dict) or not required <= member.keys()
                or member.keys() - required - {"title", "instructions"}):
            raise ValueError("请完整设置角色")
        if not isinstance(member["harness"], str):
            raise ValueError("请指定执行工具")
        source = tools.get(member["harness"])
        if not source or not source["canRun"]:
            raise ValueError("执行工具暂不可用，请刷新电脑状态")
        model, effort = member["model"], member["effort"]
        if model != "" and not valid_model(model):
            raise ValueError("请检查模型名称")
        if effort != "":
            supported = next((m["efforts"] for m in source["models"] if m["id"] == model), source["efforts"])
            if not valid_effort(effort) or effort not in supported:
                raise ValueError("该模型不支持所选思考强度")

    required = {"lead", "scout", "supervisors", "executors", "schedule", "minutes"}
    if not required <= config.keys() or config.keys() - required - EXTRA_GROUPS - {"gitDelivery", "interpreter"}:
        raise ValueError("配置不完整")
    if previous and previous.get("gitDelivery") and "gitDelivery" not in config:
        raise ValueError("请升级 iPhone 应用后再编辑，以保留 Git 交付设置")
    if previous and not EXTRA_GROUPS <= config.keys():
        members = [previous["lead"], previous["scout"], *previous["supervisors"], *previous["executors"]]
        if (any(previous.get(key) and key not in config for key in EXTRA_GROUPS) or
                any(m.get("title") or m.get("instructions") for m in members)):
            raise ValueError("请更新 iPhone 应用后再编辑，以保留现有成员和职责")
    if previous and previous.get("interpreter") and "interpreter" not in config:
        raise ValueError("请升级 iPhone 应用后再编辑，以保留翻译员设置")
    if "interpreter" in config:
        check(config["interpreter"])
    check(config["lead"])
    check(config["scout"])
    for role in ("supervisors", "executors", *EXTRA_GROUPS):
        group = config.get(role, [])
        if not isinstance(group, list) or len(group) > 32:
            raise ValueError("请检查团队人数")
        for member in group:
            check(member)


class Service:
    def __init__(self, directory: Path, show_pair: Callable[[str], None], runner=None):
        self.directory = directory
        self.identity = Identity(directory, show_pair)
        self.remote = Remote(directory, self.identity)
        self.runner = runner or harness.run
        self.engine = Engine(directory / "work.sqlite3", self.execute, mobile_workflow=True)
        self.projects = {}
        self.tools = {}
        self.urls = []
        self.usage = []
        self._scan_lock = asyncio.Lock()
        self._last_scan = 0.0
        self._upgrading = False
        self.draining = False

    async def scan(self):
        # Only one scan at a time, regardless of the number of reconnects.
        async with self._scan_lock:
            if self._last_scan and time.monotonic() - self._last_scan < 10:
                return
            results = await asyncio.gather(
                *[asyncio.to_thread(probe) for probe in (discovery.discover, harness.discover, usage.discover)],
                return_exceptions=True
            )
            for index, result in enumerate(results):
                if isinstance(result, Exception):
                    logging.warning("Probe %d failed (%s)", index, type(result).__name__)
                    continue
                if index == 0:
                    def find_repositories():
                        for item in result:
                            if name := git_host.repository(item["path"]):
                                item["gitRepository"] = name
                    await asyncio.to_thread(find_repositories)
                    self.projects = {item["id"]: item for item in result}
                elif index == 1:
                    self.tools = {item["id"]: item for item in result}
                else:
                    self.usage = result
            self._last_scan = time.monotonic()

    def snapshot(self):
        tasks = self.engine.tasks()
        for item in tasks:
            # Label only records already sent in the compact snapshot. The
            # whole roster and job details stay behind the per-task GET.
            visible = list(item.get("tokenBreakdown", ()))
            if item.get("activity"):
                visible.append(item["activity"])
            for row in visible:
                try:
                    row["nickname"] = nickname(item["id"], row["role"], row["number"])[0]
                except ValueError:
                    # A legacy, unknown seat must not hide the entire device.
                    continue
        return dict(
            deviceId=self.identity.device_id, name=self.identity.name, version=__version__,
            protocolVersion=PROTOCOL, updatedAt=int(time.time()), urls=self.urls,
            teamVersion=3, gitVersion=1, remote=self.remote.state(),
            harnesses=list(self.tools.values()), tasks=tasks, usage=self.usage + self.engine.usage(),
            projects=[dict(item, config=self.engine.config(key)) for key, item in self.projects.items()],
        )

    def project(self, project_id):
        item = self.projects.get(project_id)
        if item:
            path = discovery.project_path(item["path"])
            try:
                if path and path == Path(item["path"]) and discovery.project_id(path) == project_id:
                    return path
            except OSError:
                pass
        raise KeyError("project")

    async def execute(self, *, project_id, cwd, **kwargs):
        try:
            if self.project(project_id) != Path(cwd) and not self.engine.managed_workspace(project_id, cwd):
                raise KeyError()
        except KeyError:
            raise RuntimeError("项目已移动、被替换或不再可用，请在手机上重新选择") from None
        tool = self.tools.get(kwargs["binding"]["harness"])
        if tool and not tool["canRun"] and tool.get("unresponsive") is True:
            raise Unavailable("connection")
        if not tool or not tool["canRun"]:
            raise RuntimeError("请检查电脑执行工具的可用状态")
        try:
            result = await self.runner(cwd=cwd, **kwargs)
        except Unavailable as exc:
            self.engine.record_usage(project_id, tool["id"], exc.tokens)
            raise
        self.engine.record_usage(project_id, tool["id"], result.get("tokens"))
        return result

    @web.middleware
    async def protect(self, request, handler):
        if not network.private(request.remote):
            return error("仅限局域网或私人网络", 403)
        if request.method != "POST" or request.path != "/v1/pair":
            if not self.identity.authorized(request.headers.get("Authorization", "")):
                return error("请重新扫码配对", 401)
        if self.draining or (self._upgrading and request.method != "GET"):
            return error("服务正在升级或重新启动", 503)
        try:
            response = await handler(request)
        except KeyError:
            return error("项目或任务不存在，请刷新", 404)
        except ValueError as exc:
            return error(str(exc) or "请检查输入", 409 if "任务已更新" in str(exc) else 400)
        except web.HTTPException as exc:
            return error("请求无效", exc.status)
        except Exception as exc:
            logging.warning("Service error (%s)", type(exc).__name__)
            return error("服务暂时不可用，请稍后重试", 500)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def pair(self, request):
        args = await body(request)
        token = self.identity.pair(args.get("code"))
        if token is None:
            return error("配对码无效或已过期", 403)
        self.remote.reset()
        return web.json_response({"token": token, "deviceId": self.identity.device_id})

    async def revoke(self, request):
        self.identity.revoke()
        self.remote.reset()
        return web.json_response({"ok": True})

    async def configure_remote(self, request):
        args = await body(request)
        if args.keys() != {"access"} or not isinstance(args["access"], str):
            raise ValueError("请检查中继设置")
        auth = request.headers.get("Authorization", "")
        if not self.identity.authorized(auth):
            return error("请重新扫码配对", 401)
        try:
            result = await self.remote.configure(auth, args["access"])
        except OSError:
            return error("无法访问 Windows 凭据管理器", 503)
        return web.json_response(result)

    async def configure_stream(self, request):
        args = await body(request)
        if args.keys() != {"enabled"} or type(args["enabled"]) is not bool:
            raise ValueError("请检查备用中继设置")
        auth = request.headers.get("Authorization", "")
        if not self.identity.authorized(auth):
            return error("请重新扫码配对", 401)
        try:
            result = await self.remote.configure_stream(auth, args["enabled"])
        except OSError:
            return error("无法保存备用中继设置", 503)
        return web.json_response(result)

    async def state(self, request):
        return web.json_response(self.snapshot(), dumps=lambda value: json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ))

    async def team(self, request):
        # Fetch the frozen roster only while a task is in view. Never attach up
        # to 161 member records per task to the normal cellular heartbeat.
        task_id = request.match_info["task"]
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", task_id):
            return error("任务不存在", 404)
        try:
            data = self.engine.team(task_id)
        except (KeyError, ValueError):
            return error("任务不存在", 404)
        for member in data["members"]:
            member["costume"] = costume(task_id, member["role"], member["number"])
            member["nickname"], member["nameCategory"] = nickname(
                task_id, member["role"], member["number"]
            )
        return web.json_response(data, dumps=lambda value: json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ))

    async def refresh(self, request):
        await self.scan()
        return web.json_response({"ok": True})

    async def change(self, request):
        args = await body(request)
        # Pairing can change while awaiting a request body.
        if not self.identity.authorized(request.headers.get("Authorization", "")):
            return error("请重新扫码配对", 401)
        if self._upgrading or self.draining:
            return error("请等待服务升级完成", 503)
        pid = request.match_info.get("project")
        if pid:
            cwd = str(self.project(pid))
            if request.method == "PUT":
                validate_team(args, self.tools, self.engine.config(pid))
                if args.get("gitDelivery") is None:
                    args.pop("gitDelivery", None)
                self.engine.save_config(pid, cwd, args)
            else:
                if self.engine.config(pid) is None:
                    raise ValueError("请先保存项目分工")
                self.engine.submit(pid, args.get("goal"))
        else:
            self.engine.decide(request.match_info["task"], args.get("revision"), args.get("action"),
                               args.get("note", ""))
        return web.json_response({"ok": True})

    async def update(self, request):
        if request.method == "GET":
            try:
                return web.json_response(await updates.check())
            except RuntimeError as exc:
                return error(str(exc), 502)
        args = await body(request)
        version = args.get("version")
        if not self.identity.authorized(request.headers.get("Authorization", "")):
            return error("请重新扫码配对", 401)
        if not getattr(sys, "frozen", False):
            return error("开发模式请从源代码升级", 409)
        if not isinstance(version, str) or not version or len(version) > 17:
            raise ValueError("版本号无效")
        if self.engine.busy() or self._upgrading or self.draining:
            return error("请等待当前工作完成后再升级", 409)
        self._upgrading = True
        try:
            path = await updates.stage(self.directory / "downloads", version)
            if not self.identity.authorized(request.headers.get("Authorization", "")):
                return error("请重新扫码配对", 401)
            if self.engine.busy() or self.draining:
                return error("暂时不能切换版本", 409)
            process = windows.start_upgrade(path)
            if await asyncio.to_thread(process.wait, 20) != 0:
                return error("安装程序未能切换版本", 502)
            self.draining = True
            return web.json_response({"ok": True})
        except RuntimeError as exc:
            return error(str(exc), 502)
        finally:
            self._upgrading = False

    def application(self):
        app = web.Application(middlewares=[self.protect], client_max_size=128 * 1024)
        app.on_cleanup.append(self.remote.shutdown)
        app.add_routes([
            web.post("/v1/pair", self.pair), web.delete("/v1/pair", self.revoke),
            web.get("/v1/state", self.state), web.post("/v1/refresh", self.refresh),
            web.get("/v1/tasks/{task}/team", self.team, allow_head=False),
            web.put("/v1/remote", self.configure_remote),
            web.put("/v1/stream", self.configure_stream),
            web.put("/v1/projects/{project}/config", self.change),
            web.post("/v1/projects/{project}/tasks", self.change),
            web.post("/v1/tasks/{task}/decision", self.change),
            web.get("/v1/update", self.update, allow_head=False), web.post("/v1/update", self.update),
        ])
        return app


async def _rescan(service):
    while True:
        await asyncio.sleep(120)
        await service.scan()


async def run(data_dir: Path, show_pair, ready, stopping):
    service = Service(data_dir, show_pair)
    owner = service.identity
    beacon = network.Beacon(owner.device_id)
    listener = web.AppRunner(service.application(), access_log=None, shutdown_timeout=8,
                             auto_decompress=False, keepalive_timeout=15)
    await listener.setup()
    scanner, initial = None, None
    try:
        await web.TCPSite(listener, "0.0.0.0", network.PORT, ssl_context=owner.tls).start()
        service.remote.restore()
        ready()
        # Discovery must finish before a scheduled job checks directory identity.
        initial = asyncio.create_task(service.scan())
        request = data_dir / "pair.request"
        ips, next_probe, next_tick = [], 0, 0
        pending_pair = request.exists()
        previous_link = previous_stream = None
        while True:
            now = time.monotonic()
            if stopping():
                service.draining = True
                if not service.engine.busy() and not service._upgrading:
                    break
            if request.exists():
                request.unlink(missing_ok=True)
                pending_pair = True
            # A local, bounded diagnostic for unattended upgrades. Only fixed
            # status labels may enter the watch log, never credential details.
            link = service.remote.worker.status if service.remote.worker else "disabled"
            if link != previous_link and link in ("disabled", "connecting", "online", "offline"):
                windows._log(data_dir.parent, "relay " + link)
                previous_link = link
            secondary = service.remote.stream.status if service.remote.stream else "disabled"
            if secondary != previous_stream and secondary in ("disabled", "waiting", "online", "offline"):
                windows._log(data_dir.parent, "stream " + secondary)
                previous_stream = secondary
            if now >= next_probe:
                # Recover after pairing, a temporary vault outage or late
                # provisioning. Explicit opt-outs survive a service restart.
                if not service.draining and not service._upgrading:
                    service.remote.restore()
                try:
                    current = await asyncio.to_thread(network.addresses)
                except (OSError, network.psutil.Error):
                    current = ips
                if current != ips or (current and not beacon.zc):
                    await beacon.publish(current)
                    if owner.active:
                        pending_pair = True
                    ips = current
                    service.urls = [f"https://{ip}:{network.PORT}" for ip in ips]
                next_probe = now + 15
            if pending_pair and (ips or service.remote.worker):
                owner.display(service.urls, roaming=service.remote.recovery())
                pending_pair = False
            owner.expire()
            if initial.done() and not scanner and not service.draining and not service._upgrading:
                await initial
                await service.engine.start()
                scanner = asyncio.create_task(_rescan(service))
            if scanner and scanner.done():
                await scanner
            if scanner and now >= next_tick and not service.draining and not service._upgrading:
                await service.engine.tick()
                next_tick = now + 5
            await asyncio.sleep(1)
    finally:
        if initial:
            initial.cancel()
            await asyncio.gather(initial, return_exceptions=True)
        if scanner:
            scanner.cancel()
            await asyncio.gather(scanner, return_exceptions=True)
        await listener.cleanup()
        await service.engine.stop()
        await beacon.close()
        owner.expire(force=True)
