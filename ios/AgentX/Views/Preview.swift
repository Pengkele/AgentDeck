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
        let team = Config(
            lead: lead, supervisors: [supervisor], executors: [api, lead], scout: supervisor,
            minutes: 120, schedule: Schedule(unit: "week", every: 1)
        )
        let names = ["MAGIX", "Viewer", "Atlas", "Studio"]
        let projects = names.enumerated().map { index, name in
            Project(
                id: name.lowercased(), name: name, path: "D:\\Projects\\\(name)",
                harnesses: index == 0 ? ids : [ids[index - 1]],
                updatedAt: now - index * 30, config: index == 3 ? nil : team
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
                report: "", revision: 4, updatedAt: now - 220, createdAt: now - 500, round: 1
            ),
            WorkItem(
                id: "result", projectId: "viewer", goal: "恢复上次关闭时的窗口布局",
                phase: "awaiting_result", plan: "记住窗口尺寸与面板顺序，兼容外接屏幕。",
                report: "窗口位置与布局已保存。18 项测试通过，拔下外接屏幕后窗口会回到主屏。",
                revision: 8, updatedAt: now - 1560, createdAt: now - 3210, round: 2
            ),
            WorkItem(
                id: "working", projectId: "atlas", goal: "优化项目索引更新速度",
                phase: "verifying", plan: "只索引发生变更的文件。", report: "",
                revision: 5, updatedAt: now - 3600, createdAt: now - 5400, round: 1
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
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "2.0.0"
        return [Snapshot(
            deviceId: "00000000-0000-4000-8000-000000000000",
            name: "Studio PC", version: version, protocolVersion: 1,
            updatedAt: now, harnesses: tools, projects: projects, tasks: work, usage: usage
        )]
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
