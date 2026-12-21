import SwiftUI
import WidgetKit

private struct DashboardEntry: TimelineEntry {
    let date: Date
    let snapshot: WidgetSnapshot?

    // Show one row per tool. For multiple quota windows prefer the one
    // closest to exhaustion, leaving room for the other tools and API costs.
    var rows: [WidgetUsage] {
        var result: [WidgetUsage] = []
        for item in snapshot?.usage ?? [] {
            if let index = result.firstIndex(where: { $0.name == item.name }) {
                if let fraction = item.remaining, fraction < (result[index].remaining ?? 2) {
                    result[index] = item
                }
            } else {
                result.append(item)
            }
        }
        return result
    }
}

private struct DashboardProvider: TimelineProvider {
    func placeholder(in context: Context) -> DashboardEntry {
        let sample = WidgetSnapshot(
            updatedAt: .now, deviceName: "AgentX", decisions: 2, running: 1,
            usage: [
                WidgetUsage(id: "1", name: "Codex", detail: "剩余 68%", remaining: 0.68),
                WidgetUsage(id: "2", name: "Claude", detail: "12.6k tokens", remaining: nil),
                WidgetUsage(id: "3", name: "agy", detail: "剩余 45%", remaining: 0.45)
            ]
        )
        return DashboardEntry(date: .now, snapshot: sample)
    }

    func getSnapshot(in context: Context, completion: @escaping (DashboardEntry) -> Void) {
        let entry = DashboardEntry(date: .now, snapshot: WidgetSnapshot.load())
        completion(context.isPreview && entry.snapshot == nil ? placeholder(in: context) : entry)
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<DashboardEntry>) -> Void) {
        // Only the app owns a device token. Re-read its local snapshot when
        // WidgetCenter requests a refresh and periodically update the date label.
        let entry = DashboardEntry(date: .now, snapshot: WidgetSnapshot.load())
        completion(Timeline(entries: [entry], policy: .after(.now.addingTimeInterval(1_800))))
    }
}

private struct Dashboard: View {
    let entry: DashboardEntry
    @Environment(\.widgetFamily) private var family
    @Environment(\.widgetRenderingMode) private var mode
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.showsWidgetContainerBackground) private var showsBackground

    private var accent: Color {
        colorScheme == .dark ? Color(red: 0.40, green: 0.91, blue: 0.90)
            : Color(red: 0.08, green: 0.35, blue: 0.85)
    }

    private var inbox: URL { URL(string: "agentx://inbox")! }
    private var usage: URL { URL(string: "agentx://usage")! }
    private var projects: URL { URL(string: "agentx://projects")! }

    var body: some View {
        Group {
            if let data = entry.snapshot {
                if family == .accessoryRectangular {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("待决定 \(data.decisions) · 执行中 \(data.running)")
                            .font(.headline).widgetAccentable()
                        if let item = entry.rows.first {
                            Text("\(item.name)  \(item.detail)").font(.caption)
                        }
                        timestamp(data.updatedAt)
                    }
                } else {
                    panel(data)
                }
            } else {
                VStack(alignment: .leading, spacing: 4) {
                    Label("AgentX", systemImage: "waveform.path.ecg")
                        .font(.headline).widgetAccentable()
                    Text("打开应用同步看板").font(.caption)
                }
            }
        }
        .privacySensitive()
        .lineLimit(1)
        .minimumScaleFactor(0.78)
        .widgetURL(entry.snapshot?.decisions == 0 ? usage : inbox)
        .containerBackground(for: .widget) {
            LinearGradient(
                colors: colorScheme == .dark
                    ? [Color(red: 0.03, green: 0.07, blue: 0.15), Color(red: 0.05, green: 0.25, blue: 0.32)]
                    : [.white, Color(red: 0.85, green: 0.94, blue: 0.98)],
                startPoint: .bottomLeading, endPoint: .topTrailing
            )
        }
    }

    private func timestamp(_ time: Date) -> some View {
        HStack(spacing: 4) {
            Image(systemName: "clock")
            if Calendar.current.isDate(time, inSameDayAs: entry.date) {
                Text(time, style: .time)
            } else {
                Text(time, style: .date)
            }
        }
        .font(.caption2)
        .foregroundStyle(.secondary)
        .accessibilityLabel("上次同步 \(time.formatted(date: .abbreviated, time: .shortened))")
    }

    private func panel(_ data: WidgetSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 4) {
                if family != .systemSmall {
                    Image(systemName: "waveform.path.ecg").foregroundStyle(accent).widgetAccentable()
                }
                Text(data.deviceName).font(.caption.bold())
                Spacer(minLength: 0)
                timestamp(data.updatedAt).layoutPriority(1)
            }
            Spacer(minLength: 0)
            if family == .systemSmall {
                HStack {
                    counter(data.decisions, "待决定", highlight: true)
                    Spacer(minLength: 0)
                    counter(data.running, "执行中")
                }
                Spacer(minLength: 0)
                readings(limit: 1)
            } else {
                HStack(spacing: 14) {
                    Link(destination: inbox) {
                        counter(data.decisions, "待决定", highlight: true)
                    }
                    Link(destination: projects) { counter(data.running, "执行中") }
                    Divider().frame(height: 56)
                    Link(destination: usage) { readings(limit: 3) }
                }
                Spacer(minLength: 0)
            }
        }
    }

    private func counter(_ count: Int, _ label: String, highlight: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(String(count))
                .font(.system(size: 32, weight: .bold, design: .rounded))
                .foregroundStyle(highlight && mode == .fullColor && showsBackground ? accent : Color.primary)
                .widgetAccentable(highlight)
            Text(label).font(.caption).foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private func readings(limit: Int) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if entry.rows.isEmpty {
                Text("暂无用量数据").font(.caption).foregroundStyle(.secondary)
            }
            ForEach(entry.rows.prefix(limit)) { item in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 3) {
                        Text(item.name).font(.caption2.weight(.medium))
                        Spacer(minLength: 0)
                        Text(item.detail).font(.caption2).monospacedDigit().layoutPriority(1)
                    }
                    if let remaining = item.remaining {
                        GeometryReader { proxy in
                            Capsule().fill(.secondary.opacity(0.20))
                                .overlay(alignment: .leading) {
                                    Capsule().fill(accent)
                                        .frame(width: proxy.size.width * CGFloat(min(1, max(0, remaining))))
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
}

@main
struct AgentXWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "AgentDeckWidget", provider: DashboardProvider()) { entry in
            Dashboard(entry: entry)
        }
        .configurationDisplayName("AgentX 看板")
        .description("查看待决定的任务、订阅余额和 API 用量。")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular])
    }
}
