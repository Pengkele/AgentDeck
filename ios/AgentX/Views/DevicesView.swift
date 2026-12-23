import SwiftUI
import UserNotifications

struct DevicesView: View {
    @EnvironmentObject private var store: AgentStore
    let pair: () -> Void

    var body: some View {
        List {
            Section("已配对的电脑") {
                ForEach(store.devices) { device in
                    NavigationLink {
                        DeviceView(device: device)
                    } label: {
                        deviceRow(device)
                    }
                }
                Button(action: pair) {
                    let needsRecovery = store.devices.contains { store.relayEvidence($0.id).offerRecovery }
                    Label(needsRecovery ? "扫码连接或恢复外网" : "连接电脑", systemImage: "qrcode.viewfinder")
                }
            }
            .listRowBackground(AXPalette.panel)
            if let selected = store.snapshot {
                Section {
                    ForEach(selected.harnesses) { tool in
                        ToolSummary(tool: tool)
                    }
                    if selected.harnesses.isEmpty {
                        Text("未检测到工具").foregroundStyle(AXPalette.muted)
                    }
                } header: {
                    Text("\(selected.name) · 本机工具").textCase(nil)
                }
                .listRowBackground(AXPalette.panel)
            }
            Section {
                NotificationPreference()
                if let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String {
                    LabeledContent("iPhone 版本", value: version)
                }
            }
            .listRowBackground(AXPalette.panel)
        }
        .navigationTitle("设备")
        .axPage()
        .refreshable { try? await store.refresh() }
    }

    private func deviceRow(_ device: PairedDevice) -> some View {
        let online = store.onlineIDs.contains(device.id)
        let snapshot = store.snapshots[device.id]
        let pending = snapshot?.tasks.filter(\.needsAction).count ?? 0
        let relay = store.streaming(device.id) ? "备用" : "中继"
        let unavailable = store.reconnecting(device.id) ? "重连中" : "离线"
        return HStack(spacing: 12) {
            AXSymbol(name: "desktopcomputer")
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Text(snapshot?.name ?? device.name)
                        .font(.headline)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if device.id == store.selectedID {
                        Image(systemName: "checkmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(AXPalette.accent)
                            .accessibilityLabel("当前电脑")
                    }
                }
                if let snapshot {
                    Text("服务 \(snapshot.version) · \(pending) 项待办")
                        .font(.caption)
                        .foregroundStyle(AXPalette.muted)
                }
                if snapshot?.remote != nil || store.hasRelay(device.id) || store.streamEnabled(device.id) {
                    let readiness = store.relayReadiness(device.id)
                    Label(readiness.title, systemImage: readiness.symbol)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(readiness.color)
                        .accessibilityHint("查看外网连接详情")
                }
            }
            Spacer(minLength: 0)
            StatusPill(online ? (store.activeRoute(device.id) == .relay ? relay : "直连") : unavailable,
                       color: online ? AXPalette.success : AXPalette.caution)
                .layoutPriority(1)
        }
        .padding(.vertical, 6)
    }
}

private struct ToolSummary: View {
    let tool: Harness

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(tool.name).font(.body.weight(.medium))
                if !tool.version.isEmpty {
                    Text(tool.version)
                        .font(.caption)
                        .foregroundStyle(AXPalette.muted)
                }
            }
            Spacer(minLength: 0)
            Text(tool.canRun ? tool.auth : tool.reason)
                .foregroundStyle(tool.canRun ? AXPalette.muted : AXPalette.caution)
                .font(.footnote)
                .multilineTextAlignment(.trailing)
        }
        .padding(.vertical, 3)
    }
}

private struct NotificationPreference: View {
    @AppStorage("agentx.notificationsEnabled") private var enabled = true
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.openURL) private var openURL
    @State private var denied = false

    var body: some View {
        Toggle("审批与验收提醒", isOn: $enabled)
            .tint(AXPalette.blue)
            .task(id: scenePhase) {
                guard scenePhase == .active else { return }
                let settings = await UNUserNotificationCenter.current().notificationSettings()
                denied = settings.authorizationStatus == .denied
            }
            .onChange(of: enabled) { _, value in
                if value {
                    Task {
                        await AgentAlerts.askPermission()
                        let settings = await UNUserNotificationCenter.current().notificationSettings()
                        denied = settings.authorizationStatus == .denied
                    }
                }
            }
        if enabled && denied {
            Button("在系统设置中允许通知") {
                if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
            }
        }
    }
}

struct DeviceView: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let device: PairedDevice
    @State private var error: String?
    @State private var busy = false
    @State private var removing = false
    @State private var localOnly = false
    @State private var recovering = false

    private var snapshot: Snapshot? { store.snapshots[device.id] }
    private var online: Bool { store.onlineIDs.contains(device.id) }
    private var route: String {
        guard online else { return store.reconnecting(device.id) ? "重连中" : "离线" }
        guard store.activeRoute(device.id) == .relay else { return "本地直连" }
        return store.streaming(device.id) ? "备用加密中继" : "专用加密中继"
    }

    private var connectionNotice: String? {
        guard !store.reconnecting(device.id) else { return nil }
        guard let message = store.errors[device.id] else { return nil }
        let evidence = store.relayEvidence(device.id)
        // A fresh diagnostic can supersede a cached request to scan. Keep
        // unrelated errors, such as a service update, in the sync section.
        if !evidence.offerRecovery,
           message == DeviceConnection.missingRelay.localizedDescription ||
           message == AgentError.relayAuthorization.localizedDescription { return nil }
        if evidence.readiness == .failed || evidence.readiness == .disconnected,
           evidence.check?.message == message { return nil }
        return message
    }

    var body: some View {
        Form {
            Section {
                LabeledContent("当前连接", value: route)
                if let date = store.lastSync[device.id] {
                    LabeledContent("上次同步", value: date.formatted(date: .abbreviated, time: .shortened))
                }
                if store.selectedID != device.id {
                    Button("切换到这台电脑") { store.select(device.id) }
                } else {
                    Button("重新同步") {
                        Task {
                            do { try await store.refresh() }
                            catch { self.error = error.localizedDescription }
                        }
                    }
                    .disabled(store.isRefreshing)
                }
            } footer: {
                if let connectionNotice { Text(connectionNotice) }
            }
            .listRowBackground(AXPalette.panel)
            if snapshot?.remote != nil || store.hasRelay(device.id) || store.streamEnabled(device.id) || !online {
                RelaySettings(id: device.id) { recovering = true }
                    .listRowBackground(AXPalette.panel)
            } else if snapshot?.protocolVersion == 1 {
                Section {
                    Label("升级 Windows 服务后可使用外网连接。", systemImage: "globe")
                        .font(.footnote)
                        .foregroundStyle(AXPalette.muted)
                }
                .listRowBackground(AXPalette.panel)
            }
            if let snapshot {
                ServiceVersion(snapshot: snapshot)
                    .listRowBackground(AXPalette.panel)
                Section("本机工具") {
                    ForEach(snapshot.harnesses) { tool in
                        ToolSummary(tool: tool)
                    }
                }
                .listRowBackground(AXPalette.panel)
            }
            Section {
                Button("解除配对", role: .destructive) {
                    localOnly = false
                    removing = true
                }
                if !online && !store.reconnecting(device.id) {
                    Button("仅从 iPhone 移除", role: .destructive) {
                        localOnly = true
                        removing = true
                    }
                }
            }
            .listRowBackground(AXPalette.panel)
        }
        .disabled(busy)
        .axPage()
        .navigationTitle(snapshot?.name ?? device.name)
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $recovering) { PairingView(recovering: true) }
        .confirmationDialog(
            localOnly ? "仅从 iPhone 移除？" : "解除与这台电脑的配对？",
            isPresented: $removing,
            titleVisibility: .visible
        ) {
            Button(localOnly ? "从 iPhone 移除" : "解除配对", role: .destructive) { remove() }
            Button("取消", role: .cancel) {}
        } message: {
            Text(localOnly
                 ? "只删除手机记录，电脑上的授权仍然有效。"
                 : "授权将被撤销。已批准的工作和定时调研会继续。再次连接需要重新扫码。")
        }
        .axError($error)
    }

    private func remove() {
        busy = true
        Task {
            defer { busy = false }
            do {
                if localOnly { try store.forget(device.id) }
                else { try await store.unpair(device.id) }
                dismiss()
            } catch { self.error = error.localizedDescription }
        }
    }
}

private struct ServiceVersion: View {
    @EnvironmentObject private var store: AgentStore
    let snapshot: Snapshot
    @State private var pending: ServiceUpdate?
    @State private var current = false
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        Section("Windows 服务") {
            LabeledContent("当前版本", value: snapshot.version)
            LabeledContent("协议版本", value: String(snapshot.protocolVersion))
            Button(action: check) {
                HStack {
                    Text("检查更新")
                    Spacer()
                    if busy {
                        ProgressView()
                    } else if current {
                        Text("已是最新版本").font(.footnote).foregroundStyle(AXPalette.muted)
                    }
                }
            }
            .disabled(busy || !store.onlineIDs.contains(snapshot.deviceId) || snapshot.protocolVersion != 1)
            .confirmationDialog(
                "升级 Windows 服务？",
                isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                titleVisibility: .visible,
                presenting: pending
            ) { version in
                Button("安装 \(version.version)") { install(version) }
                Button("稍后", role: .cancel) {}
            } message: { _ in
                Text("服务将短暂重启，手机会自动重连。")
            }
            .axError($error)
        }
    }

    private func check() {
        busy = true
        current = false
        Task {
            defer { busy = false }
            do {
                let update = try await store.checkUpdate(snapshot.deviceId)
                if update.available { pending = update }
                else { current = true }
            } catch { self.error = error.localizedDescription }
        }
    }

    private func install(_ update: ServiceUpdate) {
        busy = true
        Task {
            defer { busy = false }
            do { try await store.installUpdate(snapshot.deviceId, version: update.version) }
            catch { self.error = error.localizedDescription }
        }
    }
}
