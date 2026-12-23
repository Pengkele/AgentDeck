import SwiftUI

struct RootView: View {
    @EnvironmentObject private var store: AgentStore
    @State private var pairing = false
    @State private var tab: AXTab = .inbox

    var body: some View {
        Group {
            #if DEBUG && targetEnvironment(simulator)
            if AgentXPreview.screen == "connection", let device = store.devices.first {
                NavigationStack { DeviceView(device: device) }
            } else if AgentXPreview.screen == "mascots" {
                AnimalGallery()
            } else if AgentXPreview.screen == "voice", let project = store.snapshot?.projects.first {
                NewTaskView(project: project)
            } else {
                home
            }
            #else
            home
            #endif
        }
        .sheet(isPresented: $pairing) { PairingView() }
        .tint(AXPalette.accent)
        .onOpenURL { url in
            if url.absoluteString == "agentx://pinned" {
                tab = .inbox
                if let device = store.selectedID ?? UserDefaults.standard.string(forKey: DeviceStorage.selectionKey),
                   let task = store.widgetPins[device] {
                    store.notificationRoute = NotificationRoute(deviceID: device, taskID: task)
                }
                return
            }
            guard url.scheme == "agentx", let raw = url.host, let dest = AXTab(rawValue: raw) else { return }
            tab = dest
        }
    }

    @ViewBuilder private var home: some View {
        if store.devices.isEmpty {
            WelcomeView { pairing = true }
        } else {
            DeviceTabs(tab: $tab, pairing: $pairing)
                .id(store.selectedID)
        }
    }
}

private enum AXTab: String { case inbox, projects, usage, devices }

enum Destination: Hashable {
    case project(String), team(String), work(String), history
}

private struct DeviceTabs: View {
    @EnvironmentObject private var store: AgentStore
    @Binding var tab: AXTab
    @Binding var pairing: Bool
    @State private var inboxPath: [Destination] = []
    @State private var projectsPath: [Destination] = []

    private var actions: Int {
        store.snapshot?.tasks.filter(\.needsAction).count ?? 0
    }

    private var otherActions: Int {
        store.snapshots.values
            .filter { $0.deviceId != store.selectedID }
            .reduce(0) { count, state in count + state.tasks.filter(\.needsAction).count }
    }

    var body: some View {
        TabView(selection: $tab) {
            NavigationStack(path: $inboxPath) {
                InboxView { tab = .projects }
                    .agentDestinations()
            }
            .tabItem { Label("待办", systemImage: "tray.full") }
            .badge(actions)
            .tag(AXTab.inbox)

            NavigationStack(path: $projectsPath) {
                ProjectsView()
                    .agentDestinations()
            }
            .tabItem { Label("项目", systemImage: "folder") }
            .tag(AXTab.projects)

            NavigationStack {
                UsageView()
            }
            .tabItem { Label("用量", systemImage: "chart.bar") }
            .tag(AXTab.usage)

            NavigationStack {
                DevicesView { pairing = true }
            }
            .tabItem { Label("设备", systemImage: "desktopcomputer") }
            .badge(otherActions)
            .tag(AXTab.devices)
        }
        .onChange(of: store.notificationRoute, initial: true) { _, route in
            guard let route else { return }
            guard store.devices.contains(where: { $0.id == route.deviceID }) else {
                store.notificationRoute = nil
                return
            }
            if store.selectedID != route.deviceID {
                // The newly selected device receives this route when its tabs mount.
                store.select(route.deviceID)
                return
            }
            tab = .inbox
            inboxPath = [.work(route.taskID)]
            store.notificationRoute = nil
        }
        #if DEBUG && targetEnvironment(simulator)
        .task {
            switch AgentXPreview.screen {
            case "team":
                tab = .projects
                projectsPath = [.team("magix")]
            case "review":
                tab = .inbox
                inboxPath = [.work("plan")]
            case "delivery":
                tab = .inbox
                inboxPath = [.work("result")]
            case "organization", "members":
                tab = .inbox
                inboxPath = [.work("working")]
            case let value:
                if let target = AXTab(rawValue: value) { tab = target }
            }
        }
        #endif
    }
}

private extension View {
    func agentDestinations() -> some View {
        navigationDestination(for: Destination.self) { destination in
            switch destination {
            case .project(let id): ProjectView(projectID: id)
            case .team(let id): TeamView(projectID: id)
            case .work(let id): DecisionView(itemID: id)
            case .history: HistoryView()
            }
        }
    }
}

struct DeviceMenu: View {
    @EnvironmentObject private var store: AgentStore

    var body: some View {
        Menu {
            ForEach(store.devices) { device in
                Button {
                    store.select(device.id)
                } label: {
                    let state = store.snapshots[device.id]
                    let name = state?.name ?? device.name
                    let count = state?.tasks.filter(\.needsAction).count ?? 0
                    let title = count > 0 ? "\(name) · \(count) 项待办" : name
                    Label(title, systemImage: device.id == store.selectedID ? "checkmark" : "desktopcomputer")
                }
            }
            Divider()
            Button {
                Task { try? await store.refresh() }
            } label: {
                Label("同步", systemImage: "arrow.clockwise")
            }
            .disabled(store.isRefreshing)
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(store.isOnline ? AXPalette.success : AXPalette.caution)
                    .frame(width: 7, height: 7)
                Text(store.snapshot?.name ?? store.device?.name ?? "电脑")
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: 137)
                Image(systemName: "chevron.down").font(.caption2.weight(.bold))
            }
            .fixedSize(horizontal: true, vertical: false)
            .font(.subheadline.weight(.medium))
            .foregroundStyle(AXPalette.ink)
        }
        .accessibilityLabel("切换电脑")
        .accessibilityValue(store.isOnline ? "在线" : (store.isReconnecting ? "重连中" : "离线"))
    }
}

struct ConnectionNote: View {
    @EnvironmentObject private var store: AgentStore

    var body: some View {
        if !store.canWrite {
            HStack(spacing: 12) {
                if store.isReconnecting || (store.isRefreshing && store.snapshot == nil) {
                    ProgressView()
                    Text(store.snapshot == nil ? "正在同步" : "正在重连 · 显示上次同步内容")
                } else {
                    Image(systemName: store.isOnline ? "lock" : "wifi.slash")
                    VStack(alignment: .leading, spacing: 3) {
                        Text(store.isOnline ? (store.lastError ?? "当前仅可查看") : "设备离线")
                            .fontWeight(.semibold)
                        if let date = store.lastUpdated {
                            Text("上次同步 \(date.formatted(date: .abbreviated, time: .shortened))")
                        }
                    }
                    Spacer(minLength: 0)
                    Button {
                        Task { try? await store.refresh() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .frame(width: 42, height: 42)
                    }
                    .disabled(store.isRefreshing)
                    .accessibilityLabel("重新同步")
                }
            }
            .font(.footnote)
            .foregroundStyle(AXPalette.caution)
            .padding(.horizontal, 12)
            .padding(.vertical, 5)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(AXPalette.caution.opacity(0.09), in: RoundedRectangle(cornerRadius: 13))
        }
    }
}

extension Snapshot {
    func project(_ id: String) -> Project? { projects.first { $0.id == id } }
    func harness(_ id: String) -> Harness? { harnesses.first { $0.id == id } }
    func harnessName(_ id: String) -> String { harness(id)?.name ?? id }
}

extension WorkItem {
    var date: Date { Date(timeIntervalSince1970: TimeInterval(updatedAt)) }
    var status: String {
        if phase == "recovering" { return "自动恢复中" }
        if canResume, let recovery = currentRecovery {
            return recovery.needsTime ? "待续时" : "可继续"
        }
        switch phase {
        case "research": return "前沿调研中"
        case "planning": return (reviewPass ?? 1) > 1 ? "内部复核 · 第 \(reviewPass ?? 1) 次" : "制定方案中"
        case "internal_hold": return "内审暂停"
        case "awaiting_plan": return "待审方案"
        case "executing": return "执行中"
        case "verifying": return "验证中"
        case "awaiting_result": return "待验收"
        case "delivering": return "交付中"
        case "merging": return "合并中"
        case "delivery_failed": return "交付需处理"
        case "completed": return delivery?.completionLabel ?? "已完成"
        case "cancelled": return "已取消"
        case "failed": return "需处理"
        default: return "未知阶段"
        }
    }
    var statusColor: Color {
        if phase == "recovering" { return AXPalette.accent }
        if canResume { return AXPalette.caution }
        switch phase {
        case "failed", "delivery_failed": return AXPalette.danger
        case "awaiting_result", "completed": return AXPalette.success
        case "awaiting_plan": return AXPalette.accent
        default: return AXPalette.muted
        }
    }
}
