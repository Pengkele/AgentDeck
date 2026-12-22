import SwiftUI

private func toolName(_ identifier: String) -> String {
    ["codex": "Codex", "claude": "Claude Code", "agy": "agy"][identifier] ?? identifier
}

struct AgentProgress: View {
    let activity: TaskActivity

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "waveform")
                .foregroundStyle(AXPalette.accent)
            Text(activity.nickname ?? (activity.title.isEmpty ? activity.roleLabel : activity.title))
                .lineLimit(1)
            Text("\(activity.number)/\(activity.count)")
                .monospacedDigit()
            Text("·")
            Text(toolName(activity.harness))
            Spacer(minLength: 0)
            Text(activity.stepLabel)
                .foregroundStyle(AXPalette.accent)
        }
        .font(.caption.weight(.medium))
        .foregroundStyle(AXPalette.muted)
        .accessibilityElement(children: .combine)
    }
}

struct TaskUsagePanel: View {
    let item: WorkItem

    private func member(_ row: TaskTokenUsage) -> String {
        let label = [
            "lead": "负责人", "supervisor": "监督", "scout": "调研", "executor": "执行", "acceptor": "验收", "interpreter": "翻译员"
        ][row.role] ?? "成员"
        let seat = row.nickname.map { "\($0) · \(label) \(row.number)" } ?? "\(label) \(row.number)"
        return "\(seat) · \(toolName(row.harness))"
    }

    var body: some View {
        if let total = item.tokens {
            DisclosureGroup {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(item.tokenBreakdown ?? [], id: \.self) { row in
                        Divider()
                        HStack(alignment: .firstTextBaseline) {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(member(row)).font(.subheadline.weight(.medium))
                                Text("\(row.model.isEmpty ? "默认模型" : row.model) · \(row.calls) 次上报")
                                    .font(.caption)
                                    .foregroundStyle(AXPalette.muted)
                            }
                            Spacer()
                            Text(row.tokens.formatted())
                                .font(.subheadline.monospacedDigit())
                                .layoutPriority(1)
                        }
                    }
                    Text("累计各轮已上报的 Token，含方案讨论与返工。")
                        .font(.caption)
                        .foregroundStyle(AXPalette.muted)
                }
                .padding(.top, 8)
            } label: {
                HStack {
                    Text("本任务用量").font(.subheadline.weight(.medium))
                    Spacer()
                    Text("\(total.formatted()) Token")
                        .font(.subheadline.monospacedDigit())
                }
            }
            .axPanel()
        } else {
            LabeledContent("本任务用量", value: "未上报")
                .font(.footnote)
                .foregroundStyle(AXPalette.muted)
        }
    }
}
