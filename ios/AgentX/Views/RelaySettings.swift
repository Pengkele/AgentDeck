import SwiftUI

/// A Windows heartbeat proves that the computer reached the relay. Only an
/// authenticated state read on the phone proves the complete route.
enum RelayReadiness: Equatable {
    case disabled, settingUp, testing, needsComputer, needsPhone, disconnected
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
        case .testing, .settingUp, .untested, .computerConnecting: return AXPalette.accent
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

extension AgentStore {
    func relayReadiness(_ id: String) -> RelayReadiness {
        if relayOptedOut(id) && !checkingRelay.contains(id) { return .disabled }
        return .resolve(remote: snapshots[id]?.remote, authorized: hasRelay(id),
                        online: onlineIDs.contains(id), checking: checkingRelay.contains(id),
                        passed: relayChecks[id]?.success)
    }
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

    private var state: RemoteState? { store.snapshots[id]?.remote }
    private var phoneReady: Bool { store.hasRelay(id) }
    private var readiness: RelayReadiness { store.relayReadiness(id) }
    private var check: RelayCheck? { store.relayChecks[id] }
    private var working: Bool { changing || store.checkingRelay.contains(id) }
    private var requiresCode: Bool { state?.provisioned != true && !store.canReuseRelay }
    private var canTest: Bool { phoneReady && readiness != .disabled && state?.enabled != false }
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
            if let check, !check.success, !check.message.isEmpty { return check.message }
            return state?.enabled == true ? "电脑已开通，iPhone 需要恢复授权。" : nil
        case .computerOffline:
            return state?.lastError ?? "电脑正在重连，请检查 Windows 的网络。"
        case .disconnected, .failed:
            if let check, !check.success, !check.message.isEmpty { return check.message }
            if let check, check.success, store.connectionMode(id) == .local {
                return "上次外网验证 " + check.checkedAt.formatted(.dateTime.month().day().hour().minute())
            }
            return "iPhone 暂未收到电脑响应，请确认电脑未休眠。"
        case .untested:
            return "请用 iPhone 测试到电脑的完整连接。"
        case .verified:
            guard let check, check.success else { return nil }
            return "上次验证 " + check.checkedAt.formatted(.dateTime.month().day().hour().minute())
        default: return nil
        }
    }

    private var actionTitle: String? {
        switch readiness {
        case .disabled: return "重新开启外网"
        case .needsComputer, .needsPhone:
            if !store.onlineIDs.contains(id) { return nil }
            if state?.provisioned != true && store.canReuseRelay { return "使用已有中继" }
            return "开通并验证外网"
        case .disconnected where store.connectionMode(id) != .automatic:
            return "恢复自动连接"
        case .failed, .disconnected, .computerOffline: return "修复外网连接"
        default: return nil
        }
    }

    var body: some View {
        Section {
            status
            if readiness.canRecover && (!phoneReady || check?.needsAccess == true || !store.onlineIDs.contains(id)) {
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
                } else if readiness != .disabled {
                    Menu {
                        Button { diagnosing = true } label: {
                            Label("网络诊断", systemImage: "network")
                        }
                        if canTest && state?.provisioned == true {
                            Button("重新配置中继") {
                                perform { try await store.configureRelay("automatic", for: id) }
                            }
                        }
                        if canTest || state?.enabled == true {
                            Button("关闭远程连接", role: .destructive) { confirming = true }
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
                     : "自动模式支持蜂窝网络和 VPN。可在「管理」中检查代理连接。")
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
        .confirmationDialog("关闭这台电脑的中继？", isPresented: $confirming, titleVisibility: .visible) {
            Button("关闭远程连接", role: .destructive) {
                perform { try await store.configureRelay("", for: id) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("需与电脑直连。关闭后仍可本地使用，直至手动重新开启。")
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
                if store.activeRoute(id) == .relay || store.checkingRelay.contains(id) || readiness == .disabled {
                    return
                }
            }
            if canTest && store.activeRoute(id) == .relay {
                try await store.testRelay(id)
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
