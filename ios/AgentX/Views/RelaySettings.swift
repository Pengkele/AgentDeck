import SwiftUI

/// A Windows heartbeat proves that the computer reached the relay. Only an
/// authenticated state read on the phone proves the complete route.
enum RelayReadiness: Equatable {
    case disabled, settingUp, testing, needsComputer, needsPhone, disconnected, reconnecting
    case computerConnecting, computerOffline, untested, failed, verified

    static func resolve(
        remote: RemoteState?, authorized: Bool, online: Bool, checking: Bool, passed: Bool?
    ) -> Self {
        if checking { return authorized ? .testing : .settingUp }
        if remote?.autoDisabled == true && remote?.enabled != true { return .disabled }
        if remote?.enabled == false { return .needsComputer }
        if !authorized { return .needsPhone }
        guard online else { return .disconnected }
        if remote?.status == "connecting" { return .computerConnecting }
        if remote?.status == "offline" { return .computerOffline }
        if passed == false { return .failed }
        if passed == true && remote?.enabled == true { return .verified }
        return .untested
    }

    var title: String {
        switch self {
        case .disabled: return "外网已关闭"
        case .settingUp: return "正在开通外网"
        case .testing: return "正在测试外网"
        case .needsComputer: return "电脑未开通外网"
        case .needsPhone: return "iPhone 尚未授权"
        case .disconnected: return "外网连接中断"
        case .reconnecting: return "正在恢复连接"
        case .computerConnecting: return "电脑正在连接中继"
        case .computerOffline: return "电脑中继已断开"
        case .untested: return "外网待验证"
        case .failed: return "iPhone 外网验证失败"
        case .verified: return "外网已验证"
        }
    }

    var symbol: String {
        switch self {
        case .verified: return "checkmark.shield.fill"
        case .disabled: return "lock"
        case .computerOffline, .needsComputer: return "desktopcomputer"
        case .needsPhone, .failed: return "iphone"
        case .disconnected: return "exclamationmark.triangle"
        default: return "globe"
        }
    }

    var color: Color {
        switch self {
        case .verified: return AXPalette.success
        case .disabled: return AXPalette.muted
        case .testing, .settingUp, .untested, .computerConnecting, .reconnecting: return AXPalette.accent
        default: return AXPalette.caution
        }
    }

    var canRecover: Bool {
        switch self {
        case .needsPhone, .needsComputer, .disconnected, .failed, .computerOffline: return true
        default: return false
        }
    }
}

/// Keep the two checks independent. A failed site probe cannot invalidate a
/// verified response received over the other channel (or vice versa).
struct RelayEvidence {
    let remote: RemoteState?
    let siteAllowed: Bool
    let streamAllowed: Bool
    let optedOut: Bool
    let online: Bool
    let checking: Bool
    let site: RelayCheck?
    let stream: RelayCheck?
    let lastSync: Date?
    var reconnecting = false

    private var streamPassed: Bool {
        guard !optedOut, streamAllowed, let stream, stream.success else { return false }
        // A newer computer snapshot that explicitly stopped the listener
        // supersedes an old check. A cached "waiting" status is not a test.
        if remote?.streamEnabled == false || remote?.streamStatus == "disabled" {
            return stream.checkedAt > (lastSync ?? .distantPast)
        }
        if remote?.streamStatus == "offline", (lastSync ?? .distantPast) > stream.checkedAt {
            return false
        }
        return true
    }

    private var sitePassed: Bool {
        siteAllowed && !optedOut && site?.success == true && remote?.enabled == true
            && remote?.status != "offline" && remote?.status != "connecting"
    }

    var verifiedByStream: Bool {
        streamPassed && (!sitePassed || (stream?.checkedAt ?? .distantPast) >= (site?.checkedAt ?? .distantPast))
    }

    var check: RelayCheck? {
        guard !optedOut else { return nil }
        if verifiedByStream { return stream }
        if sitePassed { return site }
        let failed = [site, streamAllowed ? stream : nil]
            .compactMap { $0 }
            .filter { !$0.success }
        return failed.max { $0.checkedAt < $1.checkedAt }
    }

    var readiness: RelayReadiness {
        if checking { return siteAllowed || streamAllowed ? .testing : .settingUp }
        if optedOut { return .disabled }
        if reconnecting && !online && (streamAllowed || siteAllowed) { return .reconnecting }
        if streamAllowed {
            guard online else { return .disconnected }
            if streamPassed || sitePassed { return .verified }
            if check != nil { return .failed }
            if remote?.streamStatus == "offline" && !siteAllowed { return .computerOffline }
            return .untested
        }
        if let site, !site.success, !site.needsAccess, !siteAllowed, remote?.enabled == true {
            return .failed
        }
        if remote?.streamEnabled == true && remote?.enabled == false { return .needsPhone }
        return .resolve(remote: remote, authorized: siteAllowed, online: online,
                        checking: false, passed: site?.success)
    }

    var offerRecovery: Bool {
        guard !optedOut, readiness.canRecover else { return false }
        // An unreachable or blocked endpoint is not evidence of an expired credential.
        if let site, !site.success { return site.needsAccess }
        return !siteAllowed && remote?.enabled == true && !streamAllowed
    }
}

extension AgentStore {
    func relayEvidence(_ id: String) -> RelayEvidence {
        let backup = streamEnabled(id)
        // Pre-upgrade cached results came from the dedicated site. Never
        // present a generic result as evidence of a successful backup check.
        let legacy = !backup && streamChecks[id] == nil ? relayChecks[id] : nil
        return RelayEvidence(
            remote: snapshots[id]?.remote, siteAllowed: hasRelay(id), streamAllowed: backup,
            optedOut: relayOptedOut(id), online: onlineIDs.contains(id), checking: checkingRelay.contains(id),
            site: siteChecks[id] ?? legacy, stream: streamChecks[id], lastSync: lastSync[id],
            reconnecting: reconnecting(id)
        )
    }

    func relayReadiness(_ id: String) -> RelayReadiness { relayEvidence(id).readiness }
}

struct RelaySettings: View {
    @EnvironmentObject private var store: AgentStore
    let id: String
    let recover: () -> Void
    @State private var changing = false
    @State private var confirming = false
    @State private var diagnosing = false
    @State private var access = ""
    @State private var error: String?

    private var evidence: RelayEvidence { store.relayEvidence(id) }
    private var state: RemoteState? { evidence.remote }
    private var readiness: RelayReadiness { evidence.readiness }
    private var check: RelayCheck? { evidence.check }
    private var working: Bool { changing || store.checkingRelay.contains(id) }
    private var requiresCode: Bool {
        readiness != .disconnected && state?.provisioned != true && !store.canReuseRelay
    }
    private var canTest: Bool {
        !evidence.optedOut && (evidence.streamAllowed || evidence.siteAllowed)
    }
    private var mode: Binding<ConnectionMode> {
        Binding(get: { store.connectionMode(id) }, set: { value in
            guard value != store.connectionMode(id) else { return }
            perform { try await store.setConnectionMode(value, for: id) }
        })
    }

    private var detail: String? {
        switch readiness {
        case .disabled:
            return "已保留本地连接，不会自动开启外网。"
        case .needsComputer:
            if let hint = state?.lastError, !hint.isEmpty { return hint }
            if let check, !check.success, !check.message.isEmpty { return check.message }
            if !store.onlineIDs.contains(id) { return nil }
            if state?.provisioned == true { return "与电脑直连后会自动开通。" }
            return store.canReuseRelay ? "可复用本机已有的中继。" : "电脑未预置中继。"
        case .needsPhone:
            if state?.streamEnabled == true && state?.enabled == false {
                return "电脑已开启备用中继，可在下方启用并验证。"
            }
            if let check, !check.success, !check.message.isEmpty { return check.message }
            return state?.enabled == true ? "电脑已开通，iPhone 需要恢复授权。" : nil
        case .computerOffline:
            if evidence.streamAllowed { return "请检查电脑的备用中继连接。" }
            return state?.lastError ?? "电脑正在重连，请检查 Windows 的网络。"
        case .disconnected, .failed:
            if let check, !check.success, !check.message.isEmpty { return check.message }
            if let check, check.success {
                return "上次外网验证 " + check.checkedAt.formatted(.dateTime.month().day().hour().minute())
            }
            return "iPhone 暂未收到电脑响应，请确认电脑未休眠。"
        case .untested:
            return "请用 iPhone 测试到电脑的完整连接。"
        case .verified:
            guard let check, check.success else { return nil }
            let route = evidence.verifiedByStream ? "备用中继" : "专用中继"
            return route + " · 上次验证 " + check.checkedAt.formatted(.dateTime.month().day().hour().minute())
        default: return nil
        }
    }

    private var actionTitle: String? {
        switch readiness {
        case .disabled: return "重新开启外网"
        case .needsComputer, .needsPhone:
            if !store.onlineIDs.contains(id) { return nil }
            if state?.streamEnabled == true && state?.enabled == false { return nil }
            if let site = evidence.site, !site.success && !site.needsAccess { return nil }
            if state?.provisioned != true && store.canReuseRelay { return "使用已有中继" }
            return "开通专用中继"
        case .disconnected where store.connectionMode(id) != .automatic:
            return "恢复自动连接"
        case .failed, .disconnected, .computerOffline:
            return evidence.site?.needsAccess == true && store.activeRoute(id) == .local ? "修复专用中继授权" : nil
        default: return nil
        }
    }

    var body: some View {
        Section {
            status
            StreamControl(id: id)
            if evidence.offerRecovery {
                Button(action: recover) {
                    Label("扫码恢复外网", systemImage: "qrcode.viewfinder")
                }
            }
            if readiness.canRecover {
                Button { diagnosing = true } label: {
                    Label("网络诊断", systemImage: "network")
                }
            }
            if let actionTitle {
                if requiresCode {
                    SecureField("专用中继接入码", text: $access)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Button(action: repair) {
                    Label(actionTitle, systemImage: "arrow.triangle.2.circlepath")
                }
                .disabled(requiresCode && !DeviceConnection.validAccess(access.trimmed))
            }
            if canTest {
                Picker("连接方式", selection: mode) {
                    ForEach(ConnectionMode.allCases) { option in
                        Text(option.title).tag(option)
                    }
                }
                .pickerStyle(.segmented)
            }
        } header: {
            HStack {
                Text("外网连接")
                Spacer()
                if working {
                    ProgressView().controlSize(.small)
                } else {
                    Menu {
                        Button { diagnosing = true } label: {
                            Label("网络诊断", systemImage: "network")
                        }
                        if store.activeRoute(id) == .local && state?.provisioned == true {
                            Button("重新配置专用中继") {
                                perform { try await store.configureRelay("automatic", for: id) }
                            }
                        }
                        if canTest || state?.enabled == true || state?.streamEnabled == true {
                            Button("关闭全部远程连接", role: .destructive) { confirming = true }
                        }
                    } label: {
                        Label("管理", systemImage: "ellipsis.circle")
                    }
                }
            }
        } footer: {
            if readiness != .disabled {
                Text(mode.wrappedValue == .local && canTest
                     ? "当前仅用本地连接。外出前可切换至「自动」。"
                     : "支持蜂窝网络和 VPN。网络诊断可分别验证两条中继。")
            }
        }
        .disabled(working)
        .sheet(isPresented: $diagnosing) {
            NavigationStack {
                RelayDiagnostics(id: id)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button("完成") { diagnosing = false }
                        }
                    }
            }
        }
        .confirmationDialog("关闭这台电脑的全部中继？", isPresented: $confirming, titleVisibility: .visible) {
            Button("关闭全部远程连接", role: .destructive) {
                perform { try await store.configureRelay("", for: id) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("需与电脑直连。将同时停用专用和备用中继，保留本地连接。")
        }
        .axError($error)
    }

    private var status: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                let onlyLocal = readiness == .disconnected && mode.wrappedValue == .local
                Label(onlyLocal ? "本地连接中断" : readiness.title, systemImage: readiness.symbol)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(readiness.color)
                if canTest {
                    Spacer(minLength: 0)
                    Button("测试外网") {
                        perform { try await store.testRelay(id) }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .layoutPriority(1)
                }
            }
            if let detail {
                Text(detail)
                    .foregroundStyle(AXPalette.muted)
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 4)
    }

    private func repair() {
        perform {
            // A disconnected phone may be away from the PC. Recover the
            // existing route first, without sending provisioning over relay.
            if readiness == .disconnected {
                try await store.setConnectionMode(.automatic, for: id)
                return
            }
            let code = state?.provisioned == true ? "automatic" : (store.canReuseRelay ? "reuse" : access.trimmed)
            guard !code.isEmpty else { throw AgentError.message("请扫码恢复外网，或填写专用接入码。") }
            try await store.configureRelay(code, for: id)
            access = ""
        }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !working else { return }
        let started = Date()
        changing = true
        Task { @MainActor in
            defer { changing = false }
            do { try await action() }
            catch is CancellationError { return }
            catch {
                // The diagnostic already appears inline when the independent
                // test failed. Avoid a duplicate alert covering its guidance.
                if let check, !check.success, check.checkedAt >= started, detail == check.message { return }
                self.error = error.localizedDescription
            }
        }
    }
}

/// Ask before a manual activation. A trusted LAN pairing can also convey
/// prior consent. Keep computer availability and iPhone consent separate.
struct StreamControl: View {
    @EnvironmentObject private var store: AgentStore
    let id: String
    @State private var enablePrompt = false
    @State private var disablePrompt = false
    @State private var error: String?
    @State private var running = false

    static let privacy = "消息只以密文经第三方 ppng.io 转发，不发送专用中继凭据。第三方可能看到 IP 地址、传输时间和数据大小。"

    private var enabled: Bool { store.streamEnabled(id) }
    private var direct: Bool { store.activeRoute(id) == .local }
    private var host: RemoteState? { store.snapshots[id]?.remote }
    private var needsUpdate: Bool { direct && host?.streamEnabled == nil }
    private var description: String {
        guard enabled else {
            if store.relayOptedOut(id) { return "外网已关闭" }
            if needsUpdate { return "请先升级 Windows 服务" }
            if direct && host?.streamEnabled == true { return "iPhone 已停用，电脑端仍开启" }
            return "iPhone 未开启"
        }
        if direct && host?.streamEnabled == false { return "电脑端未开启" }
        if let check = store.streamChecks[id] {
            if check.success {
                return "上次验证 " + check.checkedAt.formatted(date: .omitted, time: .shortened)
            }
            return "验证未通过"
        }
        if host?.streamStatus == "offline" { return "电脑端暂未连通" }
        return "等待验证"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("备用加密中继")
                        .font(.subheadline.weight(.semibold))
                    Text("ppng.io · " + description)
                        .font(.caption)
                        .foregroundStyle(AXPalette.muted)
                }
                Spacer(minLength: 0)
                if enabled {
                    Button("验证") { perform { try await store.testStream(id) } }
                        .accessibilityLabel("仅验证备用加密中继")
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                }
                Toggle("备用加密中继", isOn: Binding(
                    get: { enabled },
                    set: { desired in
                        if desired { enablePrompt = true } else { disablePrompt = true }
                    }
                ))
                .labelsHidden()
                .tint(AXPalette.blue)
                .disabled(!enabled && (store.relayOptedOut(id) || needsUpdate))
            }
            if direct && !enabled && host?.streamEnabled == true {
                Button("停用电脑端") { disablePrompt = true }
                    .buttonStyle(.borderless)
                    .font(.footnote)
            }
            if direct && enabled && host?.streamEnabled == false {
                Button("开启电脑端并验证") { enablePrompt = true }
                    .buttonStyle(.borderless)
                    .font(.footnote)
            }
        }
        .padding(.vertical, 3)
        .disabled(running || store.checkingRelay.contains(id))
        .alert("开启备用加密中继？", isPresented: $enablePrompt) {
            Button("开启并验证") { perform { try await store.setStream(true, for: id) } }
            Button("取消", role: .cancel) {}
        } message: {
            Text(Self.privacy + "\n\n电脑需已为此次配对预置备用中继，或先与 iPhone 直连一次。")
        }
        .confirmationDialog("停用备用加密中继？", isPresented: $disablePrompt, titleVisibility: .visible) {
            Button(direct ? "停用备用中继" : "在 iPhone 上停用", role: .destructive) {
                perform { try await store.setStream(false, for: id) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text(direct
                 ? "同时停用 iPhone 和电脑的备用中继。"
                 : "先在 iPhone 上停用，待与电脑直连后再停用电脑端。")
        }
        .axError($error)
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !running, !store.checkingRelay.contains(id) else { return }
        running = true
        Task { @MainActor in
            defer { running = false }
            do { try await action() }
            catch is CancellationError { return }
            catch { self.error = error.localizedDescription }
        }
    }
}
