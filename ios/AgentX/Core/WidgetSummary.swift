import Foundation

// This conversion also builds in the standard IPA so the privacy boundary can
// be tested without App Group entitlements. Never share a raw Snapshot.
extension Snapshot {
    func widgetSummary(at date: Date, pinnedTaskID: String? = nil) -> WidgetSnapshot {
        let review = tasks.filter(\.needsAction)
        let active = tasks.filter {
            ["research", "planning", "executing", "verifying", "delivering", "merging", "recovering"].contains($0.phase)
        }
        let latestMember = active.filter { $0.activity != nil }.max {
            ($0.activity?.startedAt ?? 0) < ($1.activity?.startedAt ?? 0)
        }
        let pinned = pinnedTaskID.flatMap { id in tasks.first { $0.id == id } }
        let pending = review.max { $0.updatedAt < $1.updatedAt }
        let featured = pinned ?? latestMember ?? pending ?? active.max { $0.updatedAt < $1.updatedAt }
        let rows = usage.enumerated().map { index, entry in
            Self.usageRow(index: index, entry: entry, date: date)
        }
        return WidgetSnapshot(
            updatedAt: date, deviceName: Self.shortLabel(name, fallback: "Windows"),
            decisions: review.count, running: active.count, usage: rows,
            activity: featured.map { activityRow(for: $0, pinned: pinned != nil) }
        )
    }

    private func activityRow(for task: WorkItem, pinned: Bool) -> WidgetActivity {
        let project = projects.first { $0.id == task.projectId }?.name ?? ""
        let member = task.activity
        let phase = task.needsAction && task.canResume
            ? (task.currentRecovery?.needsTime == true ? "needs_time" : "resumable") : task.phase
        return WidgetActivity(
            project: Self.shortLabel(project, fallback: "项目"), phase: phase,
            role: member?.roleLabel ?? "", number: member?.number ?? 0, count: member?.count ?? 0,
            title: Self.shortLabel(member?.nickname ?? "", fallback: Self.shortLabel(member?.title ?? "", fallback: "")),
            harness: member.map { Self.tool($0.harness) } ?? "",
            step: member?.stepLabel ?? "", round: member?.round ?? task.round,
            startedAt: member?.startedAt ?? task.updatedAt,
            tokens: task.tokens.flatMap { $0 >= 0 ? $0 : nil }, pinned: pinned
        )
    }

    // Computing totals here would double-count overlapping CLI, API, task
    // and 7-day windows. Keep one typed reading for each reported source.
    private static func usageRow(index: Int, entry: Usage, date: Date) -> WidgetUsage {
        var name = tool(entry.harness)
        if entry.harness == "agy" {
            if entry.detail == "Gemini" { name = "agy · Gemini" }
            if entry.detail == "Claude / GPT" { name = "agy · Claude/GPT" }
        }
        let expired = entry.resetsAt.map { TimeInterval($0) <= date.timeIntervalSince1970 } ?? false
        let remaining = entry.usedPercent.flatMap {
            !expired && (0...100).contains($0) ? (100 - $0) / 100 : nil
        }
        let tokens = entry.tokens.flatMap { $0 >= 0 ? $0 : nil }
        let cost = entry.cost.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        let detail: String
        if entry.usedPercent != nil {
            detail = expired ? "待刷新" : quotaWindow(entry.label)
        } else if tokens == nil && cost == nil {
            detail = "未上报"
        } else {
            switch entry.label {
            case "AgentX · 7 天", "最近会话", "最近请求": detail = entry.label
            default: detail = "本机记录"
            }
        }
        return WidgetUsage(id: "row-\(index)", name: name, detail: detail,
                           remaining: remaining, tokens: tokens, cost: cost)
    }

    private static func quotaWindow(_ text: String) -> String {
        if ["每周", "每日", "订阅额度"].contains(text) { return text }
        let parts = text.split(separator: " ")
        guard parts.count == 2, let n = Int(parts[0]), (1...100_000).contains(n),
              ["天", "小时", "分钟"].contains(String(parts[1])) else { return "订阅额度" }
        return "\(n) \(parts[1])"
    }

    private static func tool(_ id: String) -> String {
        switch id {
        case "codex": return "Codex"
        case "claude": return "Claude"
        case "agy": return "agy"
        default: return "其他"
        }
    }

    private static func shortLabel(_ value: String, fallback: String) -> String {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: " ._-()（）·"))
        guard (1...24).contains(text.count), !text.hasPrefix("."),
              text.unicodeScalars.allSatisfy({ allowed.contains($0) })
        else { return fallback }
        return text
    }
}
