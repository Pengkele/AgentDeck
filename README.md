<p align="center"><img src="ios/AgentX/Assets.xcassets/Brand.imageset/Brand.png" width="108" alt="AgentX"></p>

# AgentX · 在 iPhone 上拍板

AgentX 的任务在你自己的 Windows 电脑上运行。负责人和监督人把讨论收敛成一份方案。你在手机上批准后，执行人才能改动项目。负责人汇总测试结果，你可以验收或要求再改一轮。

**2.2.2 支持蜂窝断线重连和[原任务续跑](docs/workflow.md)。** 临时网络中断、同岗位用量受限、验收格式异常和多轮分歧由服务自动处理。等待恢复不会消耗项目工作时长。双端升级后，符合条件的旧任务可点「继续原任务」。

**2.2.1 加入[翻译员和内部复审](docs/workflow.md)。** 方案与成果准备好后，手机会先显示一份简报。点「朗读」可听取团队取舍与风险，展开原文可核对分工和证据。团队有分歧时，负责人先组织复核，未经一致同意的方案不会进入待批列表。

**2.2.0 开发版加入 [Git 交付](docs/git-delivery.md)。** 在 iPhone 的「项目 → 团队与调研」为单个仓库开启。服务从远端 `dev` 建立独立副本，核验通过后提交、推送并创建 PR。选择「验收后合并到 dev」时，需要在手机明确点「验收并合并 dev」。现有项目保留原设置，正式版下载见下方。

**AgentX 2.1.4 支持已配对的 iPhone 在外用流量首次连接备用中继。** 电脑已预先启用时，可在手机上点「开启并验证」，也可用这台电脑[单独制作的 Auto 安装包](docs/relay.md#已配对手机在外升级)自动接入。两端都能访问同一中继时，手机无需 VPN。服务也保留[同岗位接替](docs/workflow.md#同岗位接替)，遇到额度耗尽或断线时由其他成员继续。

主要用国内手机流量，且有自己的服务器和域名时，可选[自有 HTTPS 中继](relay/standalone/README.md)。需要单独部署和构建两端。下载的通用版没有预设你的服务器。

![待办、方案审批、项目和团队分工](docs/preview/workflow.png)

以上为 iPhone 模拟器演示数据。[查看完整界面与验收结果](docs/verification.md)

## 第一次使用

[下载 AgentX 2.1.4 安装合集](https://github.com/Pengkele/AgentDeck/releases/download/v2.1.4/AgentX-2.1.4.zip) · [查看最新正式版](https://github.com/Pengkele/AgentDeck/releases/latest)

1. 在已经登录 Codex、Claude Code 或 Antigravity CLI 的电脑上，以普通用户身份双击 `AgentX-Windows-2.1.4.exe`。它会自动安装、注册当前用户登录启动项并打开一次性二维码。Windows 若弹出防火墙提示，只给可信网络授权。
2. 用 Sideloadly 重签安装 iPhone 包。常规版用 `AgentX-2.1.4-Sideloadly.ipa`。需要桌面和锁屏组件、且签名支持扩展和 App Group 时选 `AgentX-2.1.4-Widgets.ipa`。iOS 最低版本为 17。覆盖安装请保留原签名团队和实际 Bundle ID，不要先卸载。1.7 的旧云端任务不会导入。
3. 在同一可信网络中用 AgentX 扫码。配对码十分钟失效，重新双击同版本安装包可以再生成一个。每台电脑只接受一位手机持有者。手机可以添加多台电脑。
4. 打开「设备 → 这台电脑」。已预置的专用中继会在直连时自动配置。电脑尚未启用备用线路时需要直连一次。打开「备用加密中继」，阅读提示后点「开启并验证」。这项可选功能通过第三方 [ppng.io](https://ppng.io/) 转发端到端密文，对方可看到 IP、时间和传输量。关闭 Wi-Fi，点「测试外网」检查实际连接。详见[蜂窝、代理和 VPN](docs/relay.md)。
5. 打开「项目」，选一个已识别的目录，保存团队与时限，提交目标。首次建议选有版本控制的小项目。若不希望模型主动消耗额度，请保持「自主调研」关闭。

在 [Releases](https://github.com/Pengkele/AgentDeck/releases) 查看已发布的安装包。开发构建可从 [iOS](https://github.com/Pengkele/AgentDeck/actions/workflows/ios.yml) 和 [Windows](https://github.com/Pengkele/AgentDeck/actions/workflows/host.yml) 成功任务的附件取得。开发构建不等同于签名升级渠道的正式版。

## 任务中的团队成员

<p align="center">
  <img src="docs/preview/organization.gif" width="310" alt="执行中的任务与团队分工">
  <img src="docs/preview/mascots.gif" width="310" alt="六种动物和各自的工作动作">
</p>

上图为原动物团队的模拟器演示。2.2.1 增加了 12 类原创形象，包含机甲、轨道、化学元素、特工和乐手。造型与名字、权限分开分配。动画跟随真实调用。点分支看同一岗位的所有成员，点「全部」查看分工、状态、调用次数、耗时和已上报的 Token。每项任务从 352 个海外人物和乐队代号中为各成员分配不重复的名字。昵称只用作标识，返工和重连后保留。

## 你会看到什么

| 手机页面 | 能做的事 |
| --- | --- |
| 待办 | 审批方案、验收、查看当前成员与阶段。任务用量可展开看成员、模型、工具和 Token 明细 |
| 项目 | 配置负责人、监督人、执行人、调研员和验收人。各组最多 32 人，可改岗位、职责、工具、模型和思考强度 |
| 用量 | 查看可用的订阅窗口、重置时间、最近会话及 AgentX 近七天已上报的 token。第三方 API 费用没有可靠来源时留空 |
| 设备 | 切换电脑、测试外网、诊断代理、扫码恢复、选择连接方式、检查更新和解除配对 |

发起任务时可用 Apple 听写，也可在语音设置里添加能返回文字的 iOS 快捷指令，调用支持该方式的 AI App。识别结果先进入草稿，点「拟定方案」才提交。安装 Widgets 版后，可在锁屏和主屏添加任务和用量看板。点任务详情右上角的图钉，可让看板持续显示指定任务及其 Token 消耗。见 [iPhone 设置](docs/ios.md)。

内部协调不要求手机一直在线。开启调研后，服务按小时、天、周或月检查项目，自主寻找改进点。调研员提出想法，负责人和监督人共同立案之后才拟案。你可以把每轮可用时间设为 1–1440 分钟，等你审批不计时。多个执行人依次修改同一工作区，遇到阻碍先联系负责人。监督人逐项核查，可另设独立验收人。任何一项不通过都会进入反馈与返工流程。已取消或崩溃的写入不会自动撤销。

## 连接和边界

- Windows 端是当前用户的常驻进程。登录后启动、崩溃后重启，锁屏可运行。电脑关机、休眠、注销、断网期间不能调度。服务不修改系统电源策略。执行中断后先只读检查已有改动，在原批准范围内继续。
- iPhone 通过固定证书的 HTTPS 连接电脑，不依赖浏览器登录或云端执行。局域网可直连。外出时可选专用中继、备用加密中继或已接入的私网。中继只处理密文和必要的路由信息，Windows 主动向外连接。不要把端口映射到公网。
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

运行独立中继测试还需 Git 工作副本和 Node.js 24.2 或更新的 24.x 版本。Windows 构建运行 `./scripts/Build-Windows.ps1`。iPhone 需要 Mac、Xcode 和 XcodeGen，或使用仓库里的 macOS Actions。服务、应用和协议独立管理版本。

[工作流与验收](docs/workflow.md) · [本机工具与权限](docs/harnesses.md) · [Windows 安装与回退](docs/windows.md) · [iPhone 与小组件](docs/ios.md) · [签名升级](docs/updates.md) · [通信协议](docs/protocol.md)
