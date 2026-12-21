<p align="center"><img src="ios/AgentX/Assets.xcassets/Brand.imageset/Brand.png" width="108" alt="AgentX"></p>

# AgentX · 在 iPhone 上拍板

AgentDeck 2.0 的任务在你自己的 Windows 电脑上运行。负责人和监督人把讨论收敛成一份方案。你在手机上批准后，执行人才能改动项目。负责人汇总测试结果，你可以验收或要求再改一轮。

![待办、方案审批、项目和团队分工](docs/preview/workflow.png)

以上为 iPhone 模拟器演示数据。[查看完整界面与验收结果](docs/verification.md)

## 第一次使用

[下载 AgentX 2.0.1 安装合集](https://github.com/Pengkele/AgentDeck/releases/download/v2.0.1/AgentX-2.0.1.zip) · [查看最新正式版](https://github.com/Pengkele/AgentDeck/releases/latest)

1. 在已经登录 Codex、Claude Code 或 Antigravity CLI 的电脑上，以普通用户身份双击 `AgentX-Windows-2.0.1.exe`。它会自动安装、注册当前用户登录启动项并打开一次性二维码。Windows 若弹出防火墙提示，只给可信网络授权。
2. 用 Sideloadly 重签安装 iPhone 包。常规版用 `AgentX-2.0.0-Sideloadly.ipa`。需要桌面和锁屏组件、且签名支持扩展和 App Group 时选 `AgentX-2.0.0-Widgets.ipa`。iOS 最低版本为 17。覆盖 1.7 请保留原签名团队和实际 Bundle ID。旧云端任务不会导入。
3. 在同一可信网络中用 AgentX 扫码。配对码十分钟失效，重新双击同版本安装包可以再生成一个。每台电脑只接受一位手机持有者。手机可以添加多台电脑。
4. 打开「项目」，选一个已识别的目录，保存团队与时限，提交目标。首次建议选有版本控制的小项目。若不希望模型主动消耗额度，请保持「自主调研」关闭。

在 [Releases](https://github.com/Pengkele/AgentDeck/releases) 查看已发布的安装包。开发构建可从 [iOS](https://github.com/Pengkele/AgentDeck/actions/workflows/ios.yml) 和 [Windows](https://github.com/Pengkele/AgentDeck/actions/workflows/host.yml) 成功任务的附件取得。开发构建不等同于签名升级渠道的正式版。

## 你会看到什么

| 手机页面 | 能做的事 |
| --- | --- |
| 待办 | 阅读方案、批准本版、提出修改意见、验收结果、核对异常 |
| 项目 | 分配负责人、1–4 名监督人、1–8 名执行人和调研员。为每个角色选电脑上的工具、模型与思考强度 |
| 用量 | 查看可用的订阅窗口、重置时间、最近会话及 AgentX 近七天已上报的 token。第三方 API 费用没有可靠来源时留空 |
| 设备 | 切换电脑、确认连接与版本、扫描更新、解除配对 |

内部协调不要求手机一直在线。开启调研后，服务按小时、天、周或月检查项目，自主寻找改进点。调研员提出想法，负责人和监督人共同立案之后才拟案。你可以把每轮可用时间设为 1–1440 分钟，等你审批不计时。多个执行人依次修改同一工作区，遇到阻碍先联系负责人。监督人逐项核查，必要时要求返工。已取消或崩溃的写入不会自动撤销。

## 连接和边界

- Windows 端是当前用户的常驻进程。登录后启动、崩溃后重启，锁屏可运行。电脑关机、休眠、注销、断网期间不能调度。服务不修改系统电源策略。意外中断的写入需重新审批。
- iPhone 通过固定证书的 HTTPS 连接电脑，不依赖浏览器登录或云端执行。局域网可直连。外出使用需要两端已有可互通的私人网络，例如 Tailscale。外出前在手机同步一次以记录组网地址。不要把端口映射到公网。
- 手机凭据存入钥匙串。配对意味着授予持有者调度这台电脑上已发现项目的权限。请保管二维码，避免接入不可信项目。模型供应商仍按电脑已有账号、API 和数据处理条款接收模型请求。模型返回的测试记录需要人工判断。
- iOS 后台刷新和组件更新时间由系统调度，锁屏提醒可能延后。需要确认当前状态时打开应用。服务断线期间手机展示上次同步内容，禁用写操作。

## 开发与发布

Windows x64 使用带 Tk 的 Python 3.14。源码模式会在前台运行并使用单独的数据目录，不会注册自启。

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m agentx
```

Windows 构建运行 `./scripts/Build-Windows.ps1`。iPhone 需要 Mac、Xcode 和 XcodeGen，或使用仓库里的 macOS Actions。服务、应用和协议独立管理版本。

[工作流与验收](docs/workflow.md) · [本机工具与权限](docs/harnesses.md) · [Windows 安装与回退](docs/windows.md) · [iPhone 与小组件](docs/ios.md) · [签名升级](docs/updates.md) · [通信协议](docs/protocol.md)
