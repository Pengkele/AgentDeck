# AgentX 1 · iPhone 与个人电脑

所有时间为整数 Unix 秒，JSON 字段为 camelCase。所有列出的字段均返回，空字符串代表未设置，? 表示可为 null。未识别的新增字段应忽略。HTTPS，扫码固定证书 DER 的 SHA256 小写 hex。Bonjour 服务 _agentx._tcp. 名称为 deviceId，小写 UUID。服务端推荐端口 47261。地址顺序优先内网或专用网络。只有通过相同证书验证后才能发送数据。

扫码内容为原始 JSON {version:1,deviceId:String,name:String,urls:[String],fingerprint:String,code:String}，code 高熵一次性，十分钟有效。POST /v1/pair {code,clientName} → {token:String,deviceId:String}。其余请求均使用 Authorization: Bearer TOKEN。错误为非 2xx {error:String} 中文。拒绝旧版本审批返回 409，请刷新。

GET /v1/state → Snapshot。读取一台设备的汇总数据，组织图和成员明细按需读取。未配置项目 config=null。

```
Snapshot { deviceId:String, name:String, version:String, protocolVersion:Int, updatedAt:Int, urls:[String]?,
           harnesses:[Harness], projects:[Project], tasks:[Task], usage:[Usage], teamVersion:Int?, gitVersion:Int?, remote:Remote? }
Remote {enabled:Bool, status:String, provisioned:Bool?, autoDisabled:Bool?, transportVersion:Int?, lastError:String?}
Harness { id:String, name:String, version:String, auth:String, models:[Model], efforts:[String], canRun:Bool, reason:String }
Model { id:String, efforts:[String] }
Project { id:String, name:String, path:String, harnesses:[String], updatedAt:Int, config:Config?, gitRepository:String? }
Config { lead:Binding, supervisors:[Binding], executors:[Binding], scout:Binding, minutes:Int, schedule:Schedule,
         coLeads:[Binding]?, additionalScouts:[Binding]?, acceptors:[Binding]?, interpreter:Binding?, gitDelivery:GitPolicy? }
GitPolicy { repository:String, mode:String }
Schedule { unit:String, every:Int }
Binding { harness:String, model:String, effort:String, title:String?, instructions:String? }
Task { id:String, projectId:String, goal:String, phase:String, plan:String, report:String, revision:Int, updatedAt:Int, createdAt:Int, round:Int, recovery:Recovery?,
       activity:Activity?, tokens:Int?, tokenBreakdown:[TaskTokenUsage]?, delivery:GitDelivery?, brief:Brief?, reviewPass:Int? }
Brief { stage:String, headline:String, tradeoff:String, risk:String, passes:Int }
GitDelivery {repository:String, mode:String, status:String?, branch:String?, base:String?, commit:String?,
             pushed:String?, pr:Int?, merged:String?, title:String?, files:Int?, paths:[String]?, checks:Int?,
             additions:Int?, deletions:Int?, passed:Bool?, error:String?, retry:String?, workspace:String?}
Recovery {stage:String, reason:String, retryAt:Int?, canResume:Bool, needsTime:Bool}
Activity {role:String, number:Int, count:Int, title:String, harness:String, step:String, round:Int, startedAt:Int, nickname:String?, assignedNumber:Int?}
TaskTokenUsage {role:String, number:Int, harness:String, model:String, tokens:Int, calls:Int, nickname:String?}
Usage { harness:String, label:String, usedPercent:Double?, resetsAt:Int?, tokens:Int?, cost:Double?, detail:String }
```

harness 为 codex、claude 或 agy，model 或 effort 空字符串为跟随本机默认。可选择本机已有模型，兼容自定义 API 别名。minutes 1–1440，unit 为 off、hour、day、week 或 month，every 1–99。usage 用量为 0–100 已用百分比，cost 为美元。phase 为 research、planning、awaiting_plan、executing、verifying、awaiting_result、delivering、merging、delivery_failed、recovering、internal_hold、completed、cancelled、failed。相同项目只允许一个未结任务。

teamVersion 从 3 起支持单个 interpreter。省略时 Windows 为新任务和新轮次复制负责人绑定中的工具、模型、强度。旧手机不能覆盖已保存的翻译员配置。成员明细的可选 costume 为非负整数，低四位表示形象，12–15 回退到岗位动物，其他位区分配色和符号。昵称仅用于展示，旧任务中的系统接替标识会在读取时同步映射。

reviewPass 为当前内审次数。brief 按任务和轮次独立保存，stage 为 plan 或 result，只在相符阶段返回，不能触发决策。ax_decisions 和 ax_resume 附表不改变核心库版本。

2.2.2 起，recovering 表示自动等待，不触发决定通知。recovery.stage 是被中断的阶段，retryAt 为下次尝试的 Unix 秒数。仅 canResume 为真时允许 resume，保留原任务、轮次、配置和批准权限。needsTime 为真时该操作另追加本轮配置的工作时长。服务从本机记录确定进度，手机不能指定执行席位、跳过审批或改变交付范围。旧版 internal_hold 没有 recovery 时沿用 cancel 和带意见的 revise。activity.step 可为 inspect，表示负责人在中断后只读核对已有改动。

teamVersion 为 2 及以上时，lead、scout 各为首位，coLeads 和 additionalScouts 各 0–31 人。executors 和 supervisors 各 1–32 人，acceptors 为 0–32 人，空数组沿用监督人验收。保存时显式提交三个新数组。title 最长 40 个 Unicode 码点，instructions 最长 1000 个。未声明支持新版团队时，手机保留旧格式与 1–8 名执行、1–4 名监督的限制。配置写入上限 2 MiB。

activity 仅在成员调用期间出现，序号从 1 开始。任务 tokens 与 tokenBreakdown 只包含工具实际返回的用量，跨轮累计，未上报的旧任务不补零。成员进度和用量变化不会改变审批 revision。

### Git 交付

`gitVersion=1` 时，团队配置支持 `gitDelivery`。repository 必须与主机发现的 gitRepository 一致。mode 按交付范围取 commit、push、pr 或 merge。显式 null 表示停用。旧客户端遗漏字段时不可覆盖已启用的策略。任务初次创建后锁定策略。未启用的项目沿用原协议。

交付任务沿用带 revision 的决策请求。awaiting_plan 仅由 approveGit 批准。全部通过后进入 delivering。完成后返回 awaiting_result，按策略使用 acceptGit 或 mergeGit。mergeGit 使任务进入 merging，核实 GitHub 合并结果后进入 completed。无变化时用 acceptGit。未通过的成果仅可 revise 或 cancel。交付失败时进入 delivery_failed，retryGit 仅重试数据库中记录的 delivering 或 merging，不重新调用模型。远端操作进行中不接受第二个决定。详见[操作与恢复](git-delivery.md)。

### 成员明细

2.1.1 增加经授权的 GET /v1/tasks/{taskId}/team，支持直连和加密中继。taskId 是小写 UUIDv4。未知或隐藏任务返回 404。客户端核对任务、轮次、阶段、审批修订和当前设备，丢弃过期响应。

    TaskTeam {taskId:String, revision:Int, round:Int, phase:String, members:[AgentMember]}
    AgentMember {role:String, number:Int, title:String, harness:String, model:String, effort:String,
                 state:String, step:String, detail:String, calls:Int, elapsedSeconds:Int,
                 startedAt:Int?, updatedAt:Int?, tokens:Int?, passedChecks:Int?, totalChecks:Int?,
                 nickname:String?, nameCategory:String?}

同一任务按 role 和 number 区分岗位，number 从 1 开始。nickname 是任务内稳定的文字昵称，nameCategory 仅在成员明细中出现。state 可为 queued、working、done、blocked、failed、skipped 或 unknown。当前调用只有 working 带 startedAt。elapsedSeconds 是本轮已结束调用累计耗时，calls 是相应调用次数。tokens 是同一任务中该岗位和绑定工具、模型的累计上报值。detail 只展示分工摘要或结构化的步骤结果。旧记录缺失时不伪造进度。附表 ax_team_progress 不更改旧服务使用的表结构或 user_version。

Windows 2.1.2 沿用 protocolVersion 1 和 teamVersion 2。接替时，activity.assignedNumber 为原分工序号，activity.number 和 nickname 属于实际调用的成员。没有接替时可省略 assignedNumber。团队图的 detail 显示原因或接替的分工，调用次数、用量及多项验收统计按实际人员归集。同一轮的不可用记录与已接替分工独立保存在 ax_handoffs 附表，不改变 user_version。旧客户端可忽略新字段。

### 中继

仅直连允许 PUT /v1/remote，发送 {access:String}。automatic 表示取用 Windows 预置凭据，空串表示关闭。成功返回 {enabled:Bool,access:String?}，只在开启时向认证手机返回站点凭据。状态接口的 remote 支持 enabled、provisioned、autoDisabled、status、transportVersion 和 lastError。版本 1 保留原始直连开通通道，版本 2 用于已有配对的离线恢复。lastError 只含固定诊断文本。详见[中继与直连](relay.md)。

2.1.3 增加仅限已配对直连的 PUT /v1/stream，发送及返回 {enabled:Bool}，按当前配对启停备用中继。remote 增加可选字段 streamEnabled 和 streamStatus（disabled、waiting、online 或 offline）。旧版缺少这两个字段时不能从该电脑上启用备用中继。enabled、status 和 transportVersion 仍描述专用站点。关闭全部远程连接会停止两条线路，重新配对后原授权失效。协议版本保持 1。

2.1.4 的本机预配置只发生在原配对两端，不新增网络接口。设备钥匙串中从未设置备用线路、没有停用或待停用记录、也未选仅本地时，应用才会尝试导入。私有 IPA 中的 AgentXStreamConsent.bin 由 1 字节格式版本、8 字节大端 Unix 秒、32 字节随机盐和 32 字节 HMAC-SHA256 组成。派生使用独立用途标签，认证范围绑定服务、版本、原设备 ID 和证书指纹。前偏超过 5 分钟、超过 30 天、已导入的时间戳或无效标签均忽略。原钥匙串写入成功后才启用，既有配对令牌不变。撤销及重新配对仍由电脑端校验。

备用通道不接收站点接入码。请求带随机 UUIDv4 和密文，回执仅含密文。请求和回执使用隔离的密钥与地址，校验请求 ID、消息方向和目标设备。有效期为 45 秒，主机在执行前持久化去重。切换线路只并发尝试读取状态，审批及其他写操作不会自动跨线路重发。

以下写请求成功均返回 {ok:true}，随后重拉状态。配置必须在提交前保存。

- PUT /v1/projects/{projectId}/config 请求体直接是 Config。
- POST /v1/projects/{projectId}/tasks 请求体 {goal:String}。
- POST /v1/tasks/{taskId}/decision 请求体 {revision:Int,action:String,note:String}。awaiting_plan 用 approve、revise，awaiting_result 用 accept、revise，可恢复的任务用 resume。旧版 failed 仍支持 retry 重新拟案。未完结的任务可 cancel。revise 必须有意见。
- POST /v1/refresh 请求体 {}，重新扫描设备，用于手动刷新。
- DELETE /v1/pair 解绑当前手机，撤销令牌。

一台 iPhone 可管理多台电脑。每台电脑保留一位持有者，再次在电脑端显示二维码并成功扫码会替换原手机。解绑不会撤销已经批准的工作或定时调研。URLs 随网络变化更新，只有内网 IPv4 与私人组网地址可用。

GET /v1/update → {version:String,available:Bool}。POST /v1/update {version:String} 会校验签名、暂存并切换到手机选定的兼容版本。存在运行中任务时拒绝升级。服务成功启动后才确认新版本，手机重新连接并核对版本。
