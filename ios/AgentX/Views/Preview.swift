#if DEBUG && targetEnvironment(simulator)
import Foundation

/// Synthetic, offline fixtures for repeatable simulator screenshot reviews.
enum AgentXPreview {
    static var screen: String {
        let args = ProcessInfo.processInfo.arguments
        guard args.contains("-AgentXPreview"), let index = args.firstIndex(of: "-Screen"),
              args.indices.contains(index + 1) else { return "" }
        return args[index + 1]
    }

    static var snapshots: [Snapshot] {
        guard screen != "scan" else { return [] }
        let now = Int(Date.now.timeIntervalSince1970)
        let ids = ["codex", "claude", "agy"]
        let lead = RoleBinding(harness: "codex", model: "", effort: "high")
        let supervisor = RoleBinding(harness: "agy", model: "", effort: "high")
        let api = RoleBinding(harness: "claude", model: "deepseek-v4", effort: "medium")
        let legacy = ProcessInfo.processInfo.arguments.contains("-LegacyTeam")
        let classicTeam = Config(
            lead: lead, supervisors: [supervisor], executors: [api, lead], scout: supervisor,
            minutes: 120, schedule: Schedule(unit: "week", every: 1)
        )
        var team = classicTeam
        if !legacy {
            team.gitDelivery = GitPolicy(repository: "example/MAGIX", mode: "merge")
            team.lead.title = "项目统筹"
            team.coLeads = [role(api, "架构设计", "评估方案对已有项目的影响。")]
            team.executors = [
                role(api, "数据回放", "优化长时段数据的分块读取。"),
                role(lead, "缓存优化", "限定预取缓存的内存峰值。"),
                role(lead, "界面开发", "拖动时间轴时保留关键标记。")
            ]
            team.acceptors = [role(supervisor, "回归测试", "按验收标准复核改动和证据。")]
            team.scout.title = "前沿跟踪"
            team.additionalScouts = [role(lead, "体验研究", "检查现有操作流程，提出改进建议。")]
        }
        let names = ["MAGIX", "Viewer", "Atlas", "Studio"]
        let projects = names.enumerated().map { index, name in
            Project(
                id: name.lowercased(), name: name, path: "D:\\Projects\\\(name)",
                harnesses: index == 0 ? ids : [ids[index - 1]],
                updatedAt: now - index * 30, config: index == 3 ? nil : (index == 0 ? team : classicTeam),
                gitRepository: legacy ? nil : "example/" + name
            )
        }
        let tools = [
            tool("codex", "Codex", "ChatGPT 账号", "gpt-5.4"),
            tool("claude", "Claude Code", "DeepSeek API", "deepseek-v4"),
            tool("agy", "Antigravity", "Google 账号", "Gemini")
        ]
        let work = [
            WorkItem(
                id: "plan", projectId: "magix",
                goal: "让长时段数据回放更流畅", phase: "awaiting_plan",
                plan: """
                在拖动时间轴时优先绘制可见片段，松手后再补齐细节。

                1. 将数据预取移到后台，取消过期请求。
                2. 限制缓存大小，保留现有导出精度。
                3. 在两小时样本上连续拖动并对比峰值内存。

                验收标准
                拖动响应低于 100 毫秒，导出结果与原版一致。
                """,
                report: "", revision: 4, updatedAt: now - 220, createdAt: now - 500, round: 1,
                tokens: 27430, tokenBreakdown: [
                    TaskTokenUsage(role: "lead", number: 1, harness: "codex", model: "", tokens: 20210, calls: 2),
                    TaskTokenUsage(role: "supervisor", number: 1, harness: "agy", model: "", tokens: 7220, calls: 1)
                ],
                brief: legacy ? nil : DecisionBrief(stage: "plan", headline: "拖动时间轴时先显示眼前这段，松手后再补齐细节。",
                    tradeoff: "团队选了按需加载。这样拖动更跟手，也不用把两小时的数据都放进内存。",
                    risk: "快速拖动时画面会短暂变粗。验收会核对导出精度是否保持不变。", passes: 3)
            ),
            WorkItem(
                id: "result", projectId: "viewer", goal: "恢复上次关闭时的窗口布局",
                phase: "awaiting_result", plan: "记住窗口尺寸与面板顺序，兼容外接屏幕。",
                report: "窗口位置与布局已保存。18 项测试通过，拔下外接屏幕后窗口会回到主屏。",
                revision: 8, updatedAt: now - 1560, createdAt: now - 3210, round: 2,
                delivery: legacy ? nil : GitDelivery(
                    repository: "example/Viewer", mode: "merge", status: "open",
                    branch: "agentx/9fe1678c-526f-4956-8308-ad1840e4d17b",
                    base: String(repeating: "f46d", count: 10),
                    commit: String(repeating: "a25c", count: 10), title: "恢复上次关闭时的窗口布局",
                    pushed: String(repeating: "a25c", count: 10), pr: 28, files: 3, additions: 84,
                    deletions: 17, paths: ["Window.swift", "Workspace.swift", "WindowTests.swift"],
                    checks: 4, passed: true),
                brief: legacy ? nil : DecisionBrief(stage: "result", headline: "重新打开窗口时，布局会自动恢复。",
                    tradeoff: "团队补上了拔掉外接屏后的处理，窗口会回到主屏。",
                    risk: "已通过 18 项测试。仍建议用你的显示器试一次。", passes: 2)
            ),
            WorkItem(
                id: "working", projectId: "magix", goal: "优化项目索引更新速度",
                phase: "executing", plan: "只索引发生变更的文件，保留现有搜索排序和导出格式。", report: "",
                revision: 5, updatedAt: now - 48, createdAt: now - 5400, round: 1,
                activity: TaskActivity(role: "executor", number: 2, count: 3, title: "缓存优化",
                                       harness: "codex", step: "execute", round: 1, startedAt: now - 90, nickname: "梅西"),
                tokens: 18635
            )
        ]
        let usage = [
            Usage(harness: "codex", label: "5 小时", usedPercent: 36, resetsAt: now + 4900,
                  tokens: nil, cost: nil, detail: "ChatGPT"),
            Usage(harness: "codex", label: "每周", usedPercent: 62, resetsAt: now + 251000,
                  tokens: nil, cost: nil, detail: "ChatGPT"),
            Usage(harness: "claude", label: "最近会话", usedPercent: nil, resetsAt: nil,
                  tokens: 64210, cost: 0.36, detail: "deepseek-v4 · 含缓存 · 估算"),
            Usage(harness: "agy", label: "5 小时", usedPercent: 17, resetsAt: now + 8100,
                  tokens: nil, cost: nil, detail: "Gemini")
        ]
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "2.1.4"
        return [Snapshot(
            deviceId: "00000000-0000-4000-8000-000000000000",
            name: "Studio PC", version: legacy ? "2.0.0" : version, protocolVersion: 1,
            updatedAt: now, harnesses: tools, projects: projects, tasks: work, usage: usage,
            teamVersion: legacy ? nil : 3,
            remote: legacy ? nil : RemoteState(enabled: true, status: "online", provisioned: true,
                                               streamEnabled: false, streamStatus: "disabled"),
            gitVersion: legacy ? nil : 1
        )]
    }

    private static func role(_ base: RoleBinding, _ title: String, _ instructions: String) -> RoleBinding {
        var member = base
        member.title = title
        member.instructions = instructions
        return member
    }

    private static func tool(_ id: String, _ name: String, _ auth: String, _ model: String) -> Harness {
        let options = ["low", "medium", "high"]
        return Harness(
            id: id, name: name, version: "", auth: auth,
            models: [HarnessModel(id: model, efforts: options)],
            efforts: options, canRun: true, reason: ""
        )
    }
}
#endif
