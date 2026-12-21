import SwiftUI

struct InboxView: View {
    @EnvironmentObject private var store: AgentStore
    let openProjects: () -> Void

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 14) {
                ConnectionNote()
                if let state = store.snapshot {
                    let tasks = state.tasks.sorted { $0.updatedAt > $1.updatedAt }
                    let decisions = tasks.filter(\.needsAction)
                    let running = tasks.filter { !$0.closed && !$0.needsAction }
                    summary(decisions.count)
                    ForEach(decisions) { item in
                        WorkCard(item: item, project: state.project(item.projectId)?.name)
                    }
                    if !running.isEmpty {
                        Text("进行中")
                            .font(.headline)
                            .foregroundStyle(AXPalette.ink)
                            .padding(.top, 9)
                            .accessibilityAddTraits(.isHeader)
                        ForEach(running) { item in
                            WorkCard(item: item, project: state.project(item.projectId)?.name)
                        }
                    } else if decisions.isEmpty {
                        Button(action: openProjects) {
                            Label("选择项目，发起任务", systemImage: "plus.circle")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                    }
                    if tasks.contains(where: \.closed) {
                        NavigationLink(value: Destination.history) {
                            HStack {
                                Label("历史任务", systemImage: "clock.arrow.circlepath")
                                Spacer()
                                Image(systemName: "chevron.right").font(.caption)
                            }
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(AXPalette.muted)
                            .padding(.vertical, 14)
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
        }
        .axPage()
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                HStack(spacing: 8) {
                    Image("Brand")
                        .resizable()
                        .frame(width: 28, height: 28)
                        .clipShape(RoundedRectangle(cornerRadius: 7))
                        .accessibilityHidden(true)
                    Text("AgentX")
                        .font(.system(.title3, design: .rounded, weight: .bold))
                        .foregroundStyle(AXPalette.ink)
                }
            }
            ToolbarItem(placement: .topBarTrailing) { DeviceMenu() }
        }
        .refreshable { try? await store.refresh() }
    }

    private func summary(_ count: Int) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 11) {
            if count > 0 {
                Text(count.formatted())
                    .font(.system(.largeTitle, design: .rounded, weight: .bold))
                    .monospacedDigit()
                    .contentTransition(.numericText())
            }
            Text(count > 0 ? "项待我决定" : "暂无待办")
                .font(.headline)
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 18)
        .frame(maxWidth: .infinity, minHeight: 82, alignment: .leading)
        .foregroundStyle(.white)
        .background(MagneticField())
        .clipShape(RoundedRectangle(cornerRadius: 19, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

struct WorkCard: View {
    let item: WorkItem
    var project: String?

    var body: some View {
        NavigationLink(value: Destination.work(item.id)) {
            VStack(alignment: .leading, spacing: 11) {
                HStack(spacing: 8) {
                    if let project {
                        Label(project, systemImage: "folder")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(AXPalette.muted)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    StatusPill(item.status, color: item.statusColor)
                        .layoutPriority(1)
                }
                Text(item.goal)
                    .font(.headline)
                    .foregroundStyle(AXPalette.ink)
                    .lineLimit(3)
                    .multilineTextAlignment(.leading)
                if let activity = item.activity {
                    AgentProgress(activity: activity)
                }
                HStack(spacing: 8) {
                    Text("第 \(item.round) 轮")
                    Text("·")
                    Text(item.date, format: .dateTime.month().day().hour().minute())
                    Spacer(minLength: 0)
                    if let tokens = item.tokens {
                        Text("\(tokens.formatted(.number.notation(.compactName))) Token")
                            .lineLimit(1).monospacedDigit()
                    }
                    Image(systemName: "chevron.right")
                        .fontWeight(.semibold)
                        .accessibilityHidden(true)
                }
                .font(.caption)
                .foregroundStyle(AXPalette.muted)
            }
            .axPanel()
        }
        .buttonStyle(.plain)
    }
}

struct HistoryView: View {
    @EnvironmentObject private var store: AgentStore
    @State private var query = ""

    private var items: [WorkItem] {
        (store.snapshot?.tasks ?? []).filter { item in
            let name = store.snapshot?.project(item.projectId)?.name ?? ""
            return item.closed && (query.isEmpty || item.goal.localizedCaseInsensitiveContains(query)
                        || name.localizedCaseInsensitiveContains(query))
        }
        .sorted { $0.updatedAt > $1.updatedAt }
    }

    var body: some View {
        ScrollView {
            LazyVStack(spacing: 14) {
                ForEach(items) { item in
                    WorkCard(item: item, project: store.snapshot?.project(item.projectId)?.name)
                }
                if items.isEmpty {
                    ContentUnavailableView.search(text: query)
                }
            }
            .padding(18)
        }
        .navigationTitle("历史任务")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $query, prompt: "搜索任务或项目")
        .axPage()
    }
}
