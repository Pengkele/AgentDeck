import SwiftUI
import WidgetKit

private struct DashboardEntry: TimelineEntry {
    let date: Date
    let snapshot: WidgetSnapshot?
}

private struct DashboardProvider: TimelineProvider {
    func placeholder(in context: Context) -> DashboardEntry {
        DashboardEntry(date: .now, snapshot: WidgetSnapshot.widgetGallerySample)
    }

    func getSnapshot(in context: Context, completion: @escaping (DashboardEntry) -> Void) {
        completion(context.isPreview ? placeholder(in: context) : DashboardEntry(date: .now, snapshot: WidgetSnapshot.load()))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<DashboardEntry>) -> Void) {
        // The app refreshes the snapshot on changes. The extension needs no
        // device credential, network access, or permission to execute work.
        let entry = DashboardEntry(date: .now, snapshot: WidgetSnapshot.load())
        completion(Timeline(entries: [entry], policy: .after(.now.addingTimeInterval(1_800))))
    }
}

private struct WidgetRoot: View {
    let entry: DashboardEntry
    let focus: WidgetFocus
    @Environment(\.widgetFamily) private var family

    var body: some View {
        WidgetLayout(family: family, focus: focus, snapshot: entry.snapshot, now: entry.date)
            .widgetURL(focus == .usage ? WidgetFocus.usage.destination :
                        (entry.snapshot?.taskLink ?? WidgetFocus.tasks.destination))
            .containerBackground(for: .widget) { WidgetBackdrop() }
    }
}

private struct AgentXWidget: Widget {
    var body: some WidgetConfiguration {
        // Preserve the historical kind, including already-added Lock Screen widgets.
        StaticConfiguration(kind: "AgentDeckWidget", provider: DashboardProvider()) { entry in
            WidgetRoot(entry: entry, focus: .overview)
        }
        .configurationDisplayName("AgentX 看板")
        .description("当前任务、成员分工与订阅用量。")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge, .accessoryRectangular])
    }
}

private struct AgentXTasks: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "AgentXTasks", provider: DashboardProvider()) { entry in
            WidgetRoot(entry: entry, focus: .tasks)
        }
        .configurationDisplayName("任务进度")
        .description("当前阶段、执行成员和待决定数量。")
        .supportedFamilies([.accessoryRectangular, .accessoryCircular, .accessoryInline])
    }
}

private struct AgentXUsage: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "AgentXUsage", provider: DashboardProvider()) { entry in
            WidgetRoot(entry: entry, focus: .usage)
        }
        .configurationDisplayName("订阅与用量")
        .description("查看用量最高的配额窗口和已报告的 token 消耗。")
        .supportedFamilies([.accessoryRectangular, .accessoryCircular, .accessoryInline])
    }
}

@main
struct AgentXWidgets: WidgetBundle {
    var body: some Widget {
        AgentXWidget()
        AgentXTasks()
        AgentXUsage()
    }
}
