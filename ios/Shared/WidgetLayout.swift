#if SHARED_WIDGETS || (DEBUG && targetEnvironment(simulator))
import SwiftUI
import WidgetKit

enum WidgetFocus: Equatable {
    case overview, tasks, usage

    var destination: URL {
        URL(string: self == .usage ? "agentx://usage" : "agentx://inbox")!
    }
}

extension WidgetSnapshot {
    var taskLink: URL {
        activity?.pinned == true ? URL(string: "agentx://pinned")! : WidgetFocus.tasks.destination
    }

    // Used exclusively by the widget gallery and simulator screenshot tests.
    static var widgetGallerySample: Self {
        WidgetSnapshot(
            updatedAt: Date(), deviceName: "Studio", decisions: 2, running: 1,
            usage: [
                WidgetUsage(id: "1", name: "Codex", detail: "5 小时", remaining: 0.62),
                WidgetUsage(id: "2", name: "Claude", detail: "最近会话", remaining: nil,
                            tokens: 12_420, cost: 0.34),
                WidgetUsage(id: "3", name: "agy", detail: "每周", remaining: 0.45)
            ],
            activity: WidgetActivity(
                project: "MAGIX", phase: "verifying", role: "监督", number: 2, count: 3,
                title: "回归测试", harness: "Codex", step: "验收", round: 2,
                startedAt: Int(Date.now.timeIntervalSince1970) - 126, tokens: 8_420
            )
        )
    }

    var busiestWindow: WidgetUsage? {
        usage.filter { $0.remaining != nil }.min { ($0.remaining ?? 1) < ($1.remaining ?? 1) }
    }

    var tokenReading: String {
        if let tokens = activity?.tokens { return "本任务 " + compactTokens(tokens) }
        if activity != nil { return "本任务用量未上报" }
        if let source = usage.first(where: { $0.tokens != nil }), let tokens = source.tokens {
            return source.name + " " + compactTokens(tokens)
        }
        return "暂无 token 数据"
    }

    /// Prefer one window per tool before using additional rows for other windows.
    /// Counts may overlap, so each reading retains its own source and time scope.
    var rows: [WidgetUsage] {
        var names = Set<String>()
        var primary: [WidgetUsage] = []
        var others: [WidgetUsage] = []
        let sorted = usage.sorted { ($0.remaining ?? 2) < ($1.remaining ?? 2) }
        for item in sorted {
            if names.insert(item.name).inserted {
                primary.append(item)
            } else {
                others.append(item)
            }
        }
        return primary + others
    }
}

private func compactTokens(_ count: Int) -> String {
    let value = count.formatted(.number.notation(.compactName).precision(.significantDigits(1...3)))
    return value + " tokens"
}

private extension WidgetUsage {
    var used: Double? { remaining.map { min(1, max(0, 1 - $0)) } }

    var reading: String {
        if let used { return "已用 \(Int((used * 100).rounded()))%" }
        if let tokens { return compactTokens(tokens) }
        if let cost { return cost.formatted(.currency(code: "USD")) }
        return detail.isEmpty ? "暂无数据" : detail
    }
}

private extension WidgetActivity {
    var phaseLabel: String {
        switch phase {
        case "research": return "调研中"
        case "planning": return "规划中"
        case "awaiting_plan": return "待审方案"
        case "executing": return "执行中"
        case "verifying": return "验证中"
        case "recovering": return "自动恢复中"
        case "resumable": return "可继续"
        case "needs_time": return "待续时"
        case "internal_hold": return "内审暂停"
        case "awaiting_result": return "待验收"
        case "delivering": return "交付中"
        case "merging": return "合并中"
        case "delivery_failed": return "交付需处理"
        case "failed": return "需处理"
        case "completed": return "已完成"
        case "cancelled": return "已取消"
        default: return "同步中"
        }
    }

    var member: String {
        let index = count > 1 && number > 0 ? " \(number)/\(count)" : ""
        return role + index
    }

    var memberDetail: String {
        [member, harness].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var stepDetail: String {
        let roundLabel = round > 0 ? "第 \(round) 轮" : ""
        return [roundLabel, step, title].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

struct WidgetBackdrop: View {
    @Environment(\.colorScheme) private var colorScheme
    var body: some View {
        LinearGradient(
            colors: colorScheme == .dark
                ? [Color(red: 0.03, green: 0.07, blue: 0.15), Color(red: 0.05, green: 0.25, blue: 0.32)]
                : [.white, Color(red: 0.85, green: 0.94, blue: 0.98)],
            startPoint: .bottomLeading, endPoint: .topTrailing
        )
    }
}

/// The same layout is rendered in WidgetKit and by the simulator review tests.
struct WidgetLayout: View {
    let family: WidgetFamily
    let focus: WidgetFocus
    let snapshot: WidgetSnapshot?
    let now: Date
    @Environment(\.colorScheme) private var colorScheme

    private var accent: Color {
        colorScheme == .dark ? Color(red: 0.4, green: 0.91, blue: 0.90)
            : Color(red: 0.08, green: 0.35, blue: 0.85)
    }

    var body: some View {
        Group {
            if let data = snapshot {
                switch family {
                case .accessoryCircular: circle(data)
                case .accessoryInline: inline(data)
                case .accessoryRectangular: rectangle(data)
                case .systemSmall: small(data)
                case .systemLarge: large(data)
                default: medium(data)
                }
            } else if family == .accessoryCircular {
                Image(systemName: "arrow.triangle.2.circlepath").accessibilityLabel("打开应用同步")
            } else {
                Label("打开 AgentX 同步", systemImage: "waveform.path.ecg")
                    .font(.caption.bold()).widgetAccentable()
            }
        }
        .privacySensitive()
        .lineLimit(1)
        .minimumScaleFactor(0.75)
        .monospacedDigit()
    }

    private func timestamp(_ data: WidgetSnapshot) -> some View {
        let date = data.updatedAt
        return HStack(spacing: 3) {
            Image(systemName: now.timeIntervalSince(date) > 1_800 ? "clock.badge.exclamationmark" : "clock")
            if Calendar.current.isDate(date, inSameDayAs: now) {
                Text(date, style: .time)
            } else {
                Text(date, style: .date)
            }
        }
        .font(.caption2)
        .foregroundStyle(.secondary)
        .accessibilityLabel("上次同步 \(date.formatted(date: .abbreviated, time: .shortened))")
    }

    private func headline(_ data: WidgetSnapshot) -> String {
        if let work = data.activity { return work.project + " · " + work.phaseLabel }
        if data.running == 0 && data.decisions == 0 { return "暂无进行中任务" }
        return "进行中 \(data.running) · 待决定 \(data.decisions)"
    }

    private func quota(_ data: WidgetSnapshot) -> String {
        guard let row = data.busiestWindow else {
            if let item = data.usage.first(where: { $0.cost != nil }), let cost = item.cost {
                return item.name + " " + cost.formatted(.currency(code: "USD"))
            }
            return "暂无订阅数据"
        }
        return row.name + " " + row.reading
    }

    private func small(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text("待决定 \(data.decisions)").font(.caption.bold()).foregroundStyle(accent).widgetAccentable()
                Spacer(minLength: 1)
                timestamp(data)
            }
            Spacer(minLength: 0)
            Text(headline(data)).font(.headline)
            if let work = data.activity {
                Text(work.memberDetail.isEmpty ? work.stepDetail : work.memberDetail)
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            Text(quota(data)).font(.caption.weight(.semibold))
            Text(data.tokenReading).font(.caption2).foregroundStyle(.secondary)
        }
    }

    private func header(_ data: WidgetSnapshot) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "waveform.path.ecg").foregroundStyle(accent).widgetAccentable()
            Text(data.deviceName).font(.caption.bold())
            Spacer(minLength: 4)
            Text("待决定 \(data.decisions) · 进行中 \(data.running)")
                .font(.caption2.weight(.medium))
            timestamp(data).layoutPriority(1)
        }
    }

    private func activity(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(headline(data)).font(.headline).widgetAccentable()
            if let work = data.activity {
                if !work.memberDetail.isEmpty {
                    Text(work.memberDetail).font(.subheadline.bold()).foregroundStyle(accent)
                }
                if !work.stepDetail.isEmpty {
                    Text(work.stepDetail).font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(data.tokenReading).font(.caption2).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func medium(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            header(data)
            HStack(spacing: 12) {
                Link(destination: data.taskLink) { activity(data) }
                Divider().frame(height: 76)
                Link(destination: WidgetFocus.usage.destination) { readings(data, expanded: false) }
            }
            .buttonStyle(.plain)
        }
    }

    private func large(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            header(data)
            Link(destination: data.taskLink) {
                HStack(alignment: .top) {
                    activity(data)
                    if let work = data.activity, work.startedAt > 0 {
                        VStack(alignment: .trailing, spacing: 4) {
                            Text(work.role.isEmpty ? "状态更新" : "开始时间")
                                .font(.caption2).foregroundStyle(.secondary)
                            Text(Date(timeIntervalSince1970: TimeInterval(work.startedAt)), style: .time)
                                .font(.caption.bold())
                        }
                    }
                }
                .padding(12)
                .background(accent.opacity(0.09), in: RoundedRectangle(cornerRadius: 15))
            }
            Link(destination: WidgetFocus.usage.destination) {
                VStack(alignment: .leading, spacing: 9) {
                    HStack {
                        Text("订阅与用量").font(.subheadline.bold())
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.secondary)
                    }
                    readings(data, expanded: true)
                }
            }
            Spacer(minLength: 0)
        }
        .buttonStyle(.plain)
    }

    private func readings(_ data: WidgetSnapshot, expanded: Bool) -> some View {
        VStack(alignment: .leading, spacing: expanded ? 10 : 7) {
            if data.usage.isEmpty {
                Text("暂无用量数据").font(.caption).foregroundStyle(.secondary)
            }
            let rows = Array(data.rows.prefix(expanded ? 4 : 3))
            ForEach(rows.indices, id: \.self) { index in
                let item = rows[index]
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 4) {
                        Text(item.name).font(.caption.weight(.medium))
                        if expanded, item.reading != item.detail {
                            Text(item.detail).font(.caption2).foregroundStyle(.secondary)
                        }
                        Spacer(minLength: 0)
                        if expanded, let cost = item.cost, item.tokens != nil {
                            Text(cost.formatted(.currency(code: "USD"))).font(.caption2)
                        }
                        Text(item.reading).font(.caption2.bold()).layoutPriority(1)
                    }
                    if let used = item.used {
                        GeometryReader { proxy in
                            Capsule().fill(.secondary.opacity(0.18))
                                .overlay(alignment: .leading) {
                                    Capsule().fill(accent).frame(width: proxy.size.width * CGFloat(used))
                                        .widgetAccentable()
                                }
                        }.frame(height: 3)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func inline(_ data: WidgetSnapshot) -> some View {
        if focus == .usage {
            if let work = data.activity {
                if let tokens = work.tokens { return Text("本任务 \(compactTokens(tokens))") }
                return Text("任务用量未上报")
            }
            return Text(quota(data))
        }
        if let work = data.activity {
            return Text(work.member.isEmpty ? work.phaseLabel : "\(work.phaseLabel) · \(work.member)")
        }
        return Text("待决定 \(data.decisions)")
    }

    private func rectangle(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            if focus == .usage {
                Text(quota(data)).font(.headline).widgetAccentable()
                Text(data.tokenReading).font(.caption)
                HStack {
                    if let window = data.busiestWindow { Text(window.detail).font(.caption2) }
                    Spacer(minLength: 1)
                    timestamp(data)
                }
            } else {
                Text(headline(data)).font(.headline).widgetAccentable()
                if let work = data.activity, !work.memberDetail.isEmpty {
                    Text(work.memberDetail).font(.caption.bold())
                } else {
                    Text(data.tokenReading).font(.caption)
                }
                HStack {
                    Text(focus == .overview ? quota(data) : data.activity?.step ?? "待决定 \(data.decisions)")
                        .font(.caption2)
                    Spacer(minLength: 1)
                    timestamp(data)
                }
            }
        }
    }

    @ViewBuilder private func circle(_ data: WidgetSnapshot) -> some View {
        if focus == .usage {
            if let row = data.busiestWindow, let used = row.used {
                Gauge(value: used) {
                    Text(row.name)
                } currentValueLabel: {
                    Text("\(Int((used * 100).rounded()))%")
                }
                .gaugeStyle(.accessoryCircular)
                .accessibilityLabel("\(row.name) \(row.detail) \(row.reading)")
            } else {
                Text("—").accessibilityLabel("暂无订阅数据")
            }
        } else {
            VStack(spacing: 0) {
                Text("\(data.decisions)").font(.title2.bold()).widgetAccentable()
                Text("待决定").font(.caption2)
            }
        }
    }
}
#endif
