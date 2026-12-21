import SwiftUI

struct ProjectsView: View {
    @EnvironmentObject private var store: AgentStore
    @State private var query = ""
    @State private var error: String?

    private var projects: [Project] {
        (store.snapshot?.projects ?? []).filter { project in
            query.isEmpty || project.name.localizedCaseInsensitiveContains(query) ||
                project.path.localizedCaseInsensitiveContains(query)
        }.sorted { $0.updatedAt > $1.updatedAt }
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 13) {
                ConnectionNote()
                ForEach(projects) { project in
                    NavigationLink(value: Destination.project(project.id)) {
                        projectRow(project)
                    }
                    .buttonStyle(.plain)
                }
                if projects.isEmpty {
                    if !query.isEmpty {
                        ContentUnavailableView.search(text: query)
                    } else if !store.isRefreshing {
                        ContentUnavailableView {
                            Label("未发现项目", systemImage: "folder")
                        } actions: {
                            Button("重新扫描") {
                                Task { await rescan() }
                            }
                            .disabled(!store.canWrite)
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 10)
        }
        .searchable(text: $query, prompt: "搜索项目或目录")
        .navigationTitle("项目")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { DeviceMenu() }
        }
        .axPage()
        .refreshable { await rescan() }
        .axError($error)
    }

    private func projectRow(_ project: Project) -> some View {
        let active = store.snapshot?.tasks.first { !$0.closed && $0.projectId == project.id }
        return HStack(alignment: .top, spacing: 12) {
            AXSymbol(name: "folder.fill")
            VStack(alignment: .leading, spacing: 7) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(project.name)
                        .font(.headline)
                        .foregroundStyle(AXPalette.ink)
                        .lineLimit(2)
                        .truncationMode(.middle)
                    Spacer(minLength: 0)
                    if let active {
                        StatusPill(active.status, color: active.statusColor)
                            .layoutPriority(1)
                    }
                }
                Text(project.path)
                    .font(.caption)
                    .foregroundStyle(AXPalette.muted)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(project.harnesses.map { store.snapshot?.harnessName($0) ?? $0 }.joined(separator: " · "))
                    .font(.caption.weight(.medium))
                    .foregroundStyle(AXPalette.accent)
                    .multilineTextAlignment(.leading)
            }
        }
        .axPanel()
    }

    private func rescan() async {
        do { try await store.refresh(rescan: store.canWrite) }
        catch { self.error = error.localizedDescription }
    }
}

struct ProjectView: View {
    @EnvironmentObject private var store: AgentStore
    let projectID: String
    @State private var compose = false

    var body: some View {
        ScrollView {
            if let state = store.snapshot, let project = state.project(projectID) {
                let items = state.tasks.filter { $0.projectId == projectID }.sorted { $0.updatedAt > $1.updatedAt }
                LazyVStack(alignment: .leading, spacing: 15) {
                    ConnectionNote()
                    Text(project.path)
                        .textSelection(.enabled)
                        .font(.footnote)
                        .foregroundStyle(AXPalette.muted)
                    NavigationLink(value: Destination.team(project.id)) {
                        teamOverview(state, config: project.config)
                    }
                    .buttonStyle(.plain)
                    if project.config != nil && !items.contains(where: { !$0.closed }) {
                        Button { compose = true } label: {
                            Label("发起任务", systemImage: "plus")
                                .frame(maxWidth: .infinity)
                        }
                        .axPrimaryAction()
                        .disabled(!store.canWrite)
                    }
                    if !items.isEmpty {
                        Text("任务")
                            .font(.headline)
                            .padding(.top, 9)
                            .accessibilityAddTraits(.isHeader)
                        ForEach(items) { item in
                            WorkCard(item: item)
                        }
                    }
                }
                .padding(18)
                .sheet(isPresented: $compose) {
                    NewTaskView(project: project)
                }
            } else {
                ContentUnavailableView("项目已离线", systemImage: "folder.badge.questionmark")
            }
        }
        .axPage()
        .navigationTitle(store.snapshot?.project(projectID)?.name ?? "项目")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { try? await store.refresh() }
    }

    private func teamOverview(_ state: Snapshot, config: Config?) -> some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                Label(config == nil ? "配置项目团队" : "团队与调研", systemImage: "person.3")
                    .foregroundStyle(AXPalette.accent)
                    .font(.headline)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right")
                    .font(.caption.bold())
                    .foregroundStyle(AXPalette.muted)
            }
            if let config {
                VStack(spacing: 10) {
                    let leads = config[.lead].count
                    let owner = config.lead.title ?? state.harnessName(config.lead.harness)
                    LabeledContent("负责人", value: leads == 1 ? owner : "\(owner) 等 \(leads) 人")
                    LabeledContent("协作", value: "\(config.supervisors.count) 名监督 · \(config.executors.count) 名执行")
                    if (state.teamVersion ?? 1) >= 2 {
                        let count = config[.acceptor].count
                        LabeledContent("成果验收", value: count == 0 ? "沿用监督人" : "\(count) 名独立验收人")
                    }
                    LabeledContent("每轮时限", value: "\(config.minutes) 分钟")
                    let scouts = config[.scout].count
                    LabeledContent("前沿调研", value: scouts == 1 ? config.schedule.summary : "\(scouts) 人 · \(config.schedule.summary)")
                }
                .font(.subheadline)
            }
        }
        .axPanel()
    }
}

extension Schedule {
    static let units = ["off", "hour", "day", "week", "month"]

    static func title(_ unit: String) -> String {
        switch unit {
        case "off": return "关闭"
        case "hour": return "小时"
        case "day": return "天"
        case "week": return "周"
        case "month": return "个月"
        default: return unit
        }
    }

    var summary: String {
        if unit == "off" { return "已关闭" }
        if every == 1 { return "每" + (unit == "month" ? "月" : Self.title(unit)) }
        return "每 \(every) \(Self.title(unit))"
    }
}
