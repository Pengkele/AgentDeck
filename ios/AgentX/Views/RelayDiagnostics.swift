import SwiftUI
import UIKit

/// Tests use a single specified transport each. Neither a LAN read nor a
/// successful fallback can make a broken channel appear to have passed.
struct RelayDiagnostics: View {
    @EnvironmentObject private var store: AgentStore
    let id: String
    @State private var site: [Phase] = [.pending, .pending, .pending]
    @State private var siteDetail: String?
    @State private var stream: Phase = .pending
    @State private var streamDetail: String?
    @State private var running = false
    @State private var copied: String?
    @State private var attempt = 0

    private enum Phase {
        case pending, running, passed, failed, unavailable, disabled, skipped
    }

    var body: some View {
        Form {
            Section {
                row("iPhone 访问站点", phase: site[0])
                row("专用中继授权", phase: site[1])
                row("电脑加密应答", phase: site[2])
            } header: {
                Text("专用中继")
            } footer: {
                if let siteDetail { Text(siteDetail) }
            }
            .listRowBackground(AXPalette.panel)

            Section {
                row("电脑加密应答", phase: stream)
            } header: {
                Text("备用加密中继 · ppng.io").textCase(nil)
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    if let streamDetail { Text(streamDetail) }
                    Text(StreamControl.privacy)
                }
            }
            .listRowBackground(AXPalette.panel)

            Section {
                domain(RemoteRelay.siteHost)
                domain("ppng.io")
            } header: {
                Text("中继域名")
            } footer: {
                Text("使用 iPhone 当前网络检测，无法判断流量是否经过代理或 VPN。")
            }
            .listRowBackground(AXPalette.panel)

            Button("重新检测") { attempt += 1 }
                .disabled(running || store.relayOptedOut(id))
                .listRowBackground(AXPalette.panel)
        }
        .axPage()
        .navigationTitle("网络诊断")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: attempt) { await diagnose() }
    }

    private func domain(_ host: String) -> some View {
        Button {
            UIPasteboard.general.string = host
            copied = host
        } label: {
            HStack {
                Text(verbatim: host)
                    .font(.system(.footnote, design: .monospaced))
                    .foregroundStyle(AXPalette.ink)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer()
                Image(systemName: copied == host ? "checkmark" : "doc.on.doc")
            }
        }
        .accessibilityLabel(copied == host ? "已复制 \(host)" : "复制域名 \(host)")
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
            case .disabled: Text("未开启").foregroundStyle(AXPalette.muted)
            case .skipped: Text("未检测").foregroundStyle(AXPalette.muted)
            }
        }
        .font(.subheadline)
    }

    @MainActor
    private func diagnose() async {
        guard !running else { return }
        running = true
        defer { running = false }
        siteDetail = nil
        streamDetail = nil
        stream = store.streamEnabled(id) ? .pending : .disabled
        guard !store.relayOptedOut(id) else {
            site = [.disabled, .skipped, .skipped]
            stream = .disabled
            siteDetail = "远程连接已关闭。"
            return
        }
        // Both encrypted probes use the same device lock. Run them in turn
        // but do not require the dedicated site to pass before testing backup.
        await diagnoseSite()
        guard !Task.isCancelled else { return }
        guard store.streamEnabled(id) else {
            stream = .disabled
            streamDetail = "可在设备详情开启备用加密中继。"
            return
        }
        stream = .running
        do {
            try await store.testStream(id)
            try Task.checkCancellation()
            stream = .passed
        } catch {
            guard !Task.isCancelled else { return }
            stream = .failed
            streamDetail = error.localizedDescription
        }
    }

    @MainActor
    private func diagnoseSite() async {
        site = [.running, .pending, .pending]
        var step = 0
        do {
            try await RemoteRelay.checkNetwork()
            try Task.checkCancellation()
            site[0] = .passed
            step = 1
            site[1] = .running
            guard try await store.checkSiteAccess(id) else {
                site[1] = .unavailable
                site[2] = .skipped
                siteDetail = "站点可达，iPhone 暂无专用中继授权。"
                return
            }
            try Task.checkCancellation()
            site[1] = .passed
            step = 2
            site[2] = .running
            try await store.testSiteRelay(id)
            try Task.checkCancellation()
            site[2] = .passed
        } catch {
            guard !Task.isCancelled else { return }
            // An encrypted probe records its own outcome. The two earlier
            // stages can fail before that probe has a chance to run.
            if step < 2 { store.recordSiteFailure(error, for: id) }
            site[step] = .failed
            for index in (step + 1)..<site.count { site[index] = .skipped }
            siteDetail = error.localizedDescription
        }
    }
}
