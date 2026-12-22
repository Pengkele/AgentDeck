import SwiftUI

extension AgentMember {
    var displayName: String {
        if let nickname, !nickname.isEmpty { return nickname }
        return "\(job) \(number)"
    }

    var job: String {
        switch role {
        case "lead": return number == 1 ? "负责人" : "协同负责人"
        case "executor": return "执行"
        case "supervisor": return "监督"
        case "scout": return "调研"
        case "acceptor": return "验收"
        case "interpreter": return "翻译员"
        default: return "成员"
        }
    }

    var tool: String {
        ["codex": "Codex", "agy": "Antigravity", "claude": "Claude Code"][harness] ?? harness
    }

    var statusText: String {
        switch state {
        case "working": return "工作中"
        case "queued": return "待命"
        case "done": return "已完成"
        case "blocked": return "受阻"
        case "failed": return "中断"
        case "skipped": return "未参与"
        default: return "暂无记录"
        }
    }

    var stateColor: Color {
        switch state {
        case "working": return AXPalette.accent
        case "done": return AXPalette.success
        case "blocked": return AXPalette.caution
        case "failed": return AXPalette.danger
        default: return AXPalette.muted
        }
    }

    var stateIcon: String {
        switch state {
        case "working": return "waveform"
        case "done": return "checkmark.circle.fill"
        case "blocked": return "exclamationmark.circle.fill"
        case "failed": return "xmark.circle.fill"
        case "queued": return "clock"
        case "skipped": return "minus.circle"
        default: return "questionmark.circle"
        }
    }

    var stage: String {
        guard !step.isEmpty else { return title.isEmpty ? job : title }
        return TaskActivity(role: role, number: number, count: 1, title: title,
                            harness: harness, step: step, round: 1, startedAt: 0).stepLabel
    }

    var reviewLabel: String? {
        guard let passedChecks, let totalChecks, totalChecks > 0 else { return nil }
        return "\(passedChecks)/\(totalChecks) 项通过"
    }

    var effortLabel: String {
        ["minimal": "最低", "low": "低", "medium": "中", "high": "高",
         "xhigh": "极高", "max": "最高", "": "默认"][effort] ?? effort
    }

    func portrait(_ size: CGFloat, live: Bool) -> some View {
        AgentMascot(role: role, number: number,
                    state: state == "working" && !live ? "unknown" : state, step: step, costume: costume)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

struct MemberGroup: Identifiable, Hashable {
    let role: String
    let members: [AgentMember]

    var id: String { role }
    var label: String {
        ["lead": "负责人", "scout": "调研", "supervisor": "监督",
         "executor": "执行", "acceptor": "验收", "interpreter": "翻译员"][role] ?? "成员"
    }
    var focus: AgentMember? {
        members.first { $0.state == "working" }
            ?? members.first { $0.state == "blocked" || $0.state == "failed" }
            ?? members.first
    }
    var finished: Int { members.filter { $0.state == "done" }.count }
    var working: Bool { members.contains { $0.state == "working" } }

    static func chart(_ members: [AgentMember]) -> [MemberGroup] {
        let groups = Dictionary(grouping: members, by: \.role)
        let main = ["lead", "scout", "supervisor", "executor", "acceptor", "interpreter"]
        let roles = main + groups.keys.filter { !main.contains($0) }.sorted()
        return roles.compactMap { role in
            guard let rows = groups[role] else { return nil }
            return MemberGroup(role: role, members: rows.sorted { $0.number < $1.number })
        }
    }
}

// Only the running member owns a ticking label. The elapsed value for a stopped
// member comes directly from Windows and never advances on an offline screen.
struct AgentClockLabel: View {
    let member: AgentMember
    let live: Bool

    var body: some View {
        Group {
            if live && member.state == "working", let start = member.startedAt {
                TimelineView(.periodic(from: .now, by: 1)) { timeline in
                    let elapsed = max(0, Int(timeline.date.timeIntervalSince1970) - start)
                    Text(Self.duration(elapsed + member.elapsedSeconds))
                }
            } else {
                Text(Self.duration(member.elapsedSeconds))
            }
        }
        .monospacedDigit()
    }

    nonisolated static func duration(_ seconds: Int) -> String {
        let n = max(0, seconds)
        if n >= 3600 { return String(format: "%d:%02d:%02d", n / 3600, n / 60 % 60, n % 60) }
        return String(format: "%02d:%02d", n / 60, n % 60)
    }
}
