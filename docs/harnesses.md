# 本机模型与执行权限

AgentX 使用登录 Windows 的用户已经安装的命令行工具。账号和 API 设置留在电脑上。手机选择工具、模型和思考强度，不能指定程序路径、Shell 命令或权限参数。工作目录必须是服务发现并在执行前重新核对的项目。

## Windows 无人值守

AgentX 发起的 Codex 进程固定使用非交互审批。手机批准方案后，项目内的常规执行无需再次点击。服务优先请求 MXC，旧版沙盒使用受限制的用户令牌，避免代理端口变化时重复发起管理员初始化。显式指定只用 MXC 的配置会保留。AgentX 不改全局 Codex 配置、系统防火墙和 UAC，不替用户批准提权。组织策略禁止所选实现时，工具可能返回权限错误。

受限令牌回退的网络隔离弱于管理员预配置的旧沙盒，也不支持禁止读取指定路径。仅用于受信任的项目。适用条件见 [Codex Windows 沙盒](https://learn.chatgpt.com/docs/windows/windows-sandbox)。验收人与监督人使用相同的只读权限，自定义名称或职责不能改变这一点。

## 手机能选择什么

| 工具 | 模型与强度来源 | 账号来源 |
| --- | --- | --- |
| Codex | 本机模型缓存中可见的模型、各自支持的推理级别和配置的默认模型 | 本机登录状态或已配置的模型提供方 |
| Claude Code | 用户配置的模型、允许列表、API 别名和 CLI 声明的强度 | 用户设置中的服务类型及 CLI 登录状态 |
| Antigravity CLI | `agy models` 的实际输出，按模型合并强度变体 | 本机 Google 账号或 Gemini API 配置 |

模型和强度留空时沿用电脑默认值。Claude Code 没有统一的第三方 API 模型目录，可填写服务方提供的模型 ID。自定义模型的思考强度需要服务方支持。账号标签和能力检测无法证明剩余额度、联网状态或订阅是否允许一次具体调用。

新团队默认让各角色使用同一种工具的独立会话。分工页可以逐人更换工具。给项目增加另一个模型提供方之前，请确认项目内容可以由该提供方处理。

agy 支持 `--effort` 时，`example-low` 和 `example-high` 会显示为同一个模型 `example`，另选 low 或 high。旧配置中的后缀在未另选强度时保留。缺少该选项的版本直接显示各个变体。固定强度模型不提供强度选择。

## 权限和验证

负责人、监督人和调研员只读。人工通过方案后，工作流才会以执行人身份调用可编辑工具。所有角色都通过标准输入接收提示，不经命令解释器拼接。Windows 为每次调用建立独立的作业对象，先把挂起的进程加入作业，再允许程序运行。取消、超时或服务退出后，同一作业内的进程树会被终止。之前写入的文件会保留，重新执行前应先核对现场。

| 工具 | 只读角色 | 执行人 |
| --- | --- | --- |
| Codex | `read-only` 沙箱，调研员可用原生搜索 | `workspace-write` 沙箱，可在批准的工作区改文件及运行项目测试 |
| Claude Code | `--restricted`，限定文件读取和搜索工具，调研员增加网页搜索 | 在相同限制下增加编辑、写入和 Notebook 编辑，不开放 Shell |
| agy | `plan` 叠加禁止写入及执行命令的规则 | `accept-edits` 和终端沙箱，命令仍受本机策略约束 |

若验收需要跑自动测试，建议至少一名执行人和一名监督人使用 Codex。监督人的只读环境可能阻止需要写文件的测试，此时应要求执行人提供测试记录，再由监督人核查代码和证据。权限不足时，AgentX 不会替用户确认工具的交互请求。工具没有返回完整结果时任务会中止或交由工作流协调。

请只接入本人信任的工作区和本机配置。上述权限由对应 CLI 实施，仍须信任本地安装、已启用的用户钩子以及组织管理策略。Codex 遇到非 Git 目录时，仅在本机 Codex 已明确将同一目录标为受信任时使用例外。AgentX 不会给目录写入信任设置。

## 识别额度和连接故障

从 Windows 2.1.2 起，服务使用 CLI 的结构化失败结果、明确的工具错误和网络异常识别额度、限流与连接问题。项目文件、提示词或正常回复中的错误字样不会单独触发换人。遇到授权拒绝、参数错误、格式校验失败或本机沙箱权限问题时，按原流程处理。

当同岗位还有可用成员时，Windows 可以识别 agy 的持续重试。两次连续失败事件和当前进程对应的重试诊断互相印证后，服务中止此调用并转交。缺少可信诊断时等待工具的明确失败结果或本轮超时。详细规则见[同岗位接替](workflow.md#同岗位接替)。

## 开发验证

安装三款 CLI 后，可用下列命令在临时目录模拟限流和服务不可用。每个场景先让另一位负责人接替拟案，再模拟用户批准，让另一位执行人接替执行，并核对验收证据和用量。

    python -m scripts.check_handoff --status 429 --agy-lead
    python -m scripts.check_handoff --status 503 --agy-lead

本机有三种 CLI 时，可从仓库根目录运行 `python -m scripts.check_workflow`。它建立临时账户目录与只监听本机的模拟模型服务，通过固定证书的 HTTPS 配对、发起任务和审核。真实 Codex 拟案，Claude Code 审阅，重启工作流后确认方案仍待批准，然后模拟手机批准，让 agy 在一次性目录实际写入标记文件，复核、汇报并验收。测试程序独立检查批准前文件不存在、批准后内容正确。此项不接入真实手机，不验证模型决策质量。

在项目根目录使用安装了依赖的 Python，运行 `python -m pytest tests/test_harness.py` 可验证权限、模型映射、回复解析和进程清理。该测试不调用已安装的模型工具。

另有可选的本地回环验证。脚本只调用列出的 CLI，建立临时用户目录，使用占位密钥和仅监听本机的模拟服务。只有在本机收到测试提示并且 CLI 返回预期内容时才算通过。

```powershell
python scripts/check_harnesses.py codex claude agy
python scripts/check_harnesses.py --role executor codex claude agy
```

在 Windows 上已用 Codex 0.179.0、Claude Code 2.1.353 和 agy 1.6.1 验证这两条路径。模拟服务每次请求固定返回 20 个 token 的用量。测试未使用真实账号推理，也未核验真实计费。

以下命令还会让本机模拟服务请求写入一个临时测试文件，验证负责人和验收人被阻止、执行人可写入。Codex 探针需使用支持 exec_command 的 Windows 版本。文件随临时目录清理。

```powershell
python scripts/check_harnesses.py codex --role lead --probe-edits
python scripts/check_harnesses.py codex --role executor --probe-edits
python scripts/check_harnesses.py codex --role acceptor --probe-edits
python scripts/check_harnesses.py agy --probe-edits
python scripts/check_harnesses.py agy --role executor --probe-edits
```

参数和权限细节见 [Codex 非交互模式](https://developers.openai.com/codex/noninteractive/)、[Claude Code 命令行参考](https://code.claude.com/docs/en/cli-reference)、[Antigravity 非交互模式](https://antigravity.google/docs/cli/headless/)、[Antigravity 权限](https://antigravity.google/docs/permissions/?tab=cli) 和 [推理强度](https://antigravity.google/docs/cli/commands/effort/)。
