import SwiftUI
import UIKit

/// No LAN read is allowed to stand in for any of these checks.
struct RelayDiagnostics: View {
    @EnvironmentObject private var store: AgentStore
    let id: String
    @State private var steps: [Phase] = [.pending, .pending, .pending]
    @State private var detail: String?
    @State private var running = false
    @State private var copied = false
    @State private var attempt = 0

    private enum Phase {
        case pending, running, passed, failed, unavailable
    }

    var body: some View {
        Form {
            Section {
                row("iPhone 访问中继", phase: steps[0])
                row("中继授权", phase: steps[1])
                row("电脑加密应答", phase: steps[2])
            } footer: {
                if let detail { Text(detail) }
            }
            .listRowBackground(AXPalette.panel)

            Section {
                Text(RemoteRelay.siteHost)
                    .font(.system(.footnote, design: .monospaced))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                Button {
                    UIPasteboard.general.string = RemoteRelay.siteHost
                    copied = true
                } label: {
                    Label(copied ? "已复制域名" : "复制域名", systemImage: copied ? "checkmark" : "doc.on.doc")
                }
            } header: {
                Text("代理与 VPN")
            } footer: {
                Text("中继使用系统网络。若第一步失败，请确认 AgentX 已获准使用蜂窝数据，并检查代理能否通过 HTTPS 访问上方域名。")
            }
            .listRowBackground(AXPalette.panel)

            Button("重新检测") { attempt += 1 }
                .disabled(running)
                .listRowBackground(AXPalette.panel)
        }
        .navigationTitle("网络诊断")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: attempt) { await diagnose() }
    }

    private func row(_ text: String, phase: Phase) -> some View {
        HStack {
            Text(text)
            Spacer()
            switch phase {
            case .pending: Text("待检测").foregroundStyle(AXPalette.muted)
            case .running: ProgressView().controlSize(.small)
            case .passed: Label("通过", systemImage: "checkmark.circle.fill").foregroundStyle(AXPalette.success)
            case .failed: Label("失败", systemImage: "exclamationmark.circle").foregroundStyle(AXPalette.caution)
            case .unavailable: Text("未配置").foregroundStyle(AXPalette.muted)
            }
        }
        .font(.subheadline)
    }

    @MainActor
    private func diagnose() async {
        guard !running else { return }
        running = true
        defer { running = false }
        steps = [.running, .pending, .pending]
        detail = nil
        var step = 0
        do {
            try await RemoteRelay.checkNetwork()
            try Task.checkCancellation()
            steps[0] = .passed
            step = 1
            steps[1] = .running
            guard try await store.checkSiteAccess(id) else {
                steps[1] = .unavailable
                detail = "中继地址可达。回到设备页扫码恢复外网，或在直连电脑时自动开通。"
                return
            }
            try Task.checkCancellation()
            steps[1] = .passed
            step = 2
            steps[2] = .running
            try await store.testRelay(id)
            try Task.checkCancellation()
            steps[2] = .passed
            detail = "已通过加密中继收到这台电脑的最新状态。"
        } catch {
            guard !Task.isCancelled else { return }
            steps[step] = .failed
            detail = error.localizedDescription
        }
    }
}
