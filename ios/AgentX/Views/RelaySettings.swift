import SwiftUI

struct RelaySettings: View {
    @EnvironmentObject private var store: AgentStore
    let id: String
    @State private var changing = false
    @State private var confirming = false
    @State private var access = ""
    @State private var error: String?

    private var state: RemoteState? { store.snapshots[id]?.remote }
    private var enabled: Bool { store.hasRelay(id) }
    private var requiresCode: Bool { state?.provisioned != true && !store.canReuseRelay }
    private var mode: Binding<ConnectionMode> {
        Binding(get: { store.connectionMode(id) }, set: { value in
            guard !changing, value != store.connectionMode(id) else { return }
            perform { try await store.setConnectionMode(value, for: id) }
        })
    }

    private var relayStatus: String {
        guard store.onlineIDs.contains(id) else { return "未连接" }
        switch state?.status {
        case "online": return "在线"
        case "connecting": return "连接中"
        case "offline": return "重连中"
        default: return "未开启"
        }
    }

    var body: some View {
        Section {
            if enabled {
                Picker("连接方式", selection: mode) {
                    ForEach(ConnectionMode.allCases) { option in
                        Text(option.title).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                LabeledContent("电脑中继", value: relayStatus)
                Button("关闭远程连接", role: .destructive) { confirming = true }
            } else {
                if requiresCode {
                    SecureField("专用中继接入码", text: $access)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Button {
                    let input = state?.provisioned == true ? "automatic" : (store.canReuseRelay ? "reuse" : access)
                    perform {
                        try await store.configureRelay(input, for: id)
                        access = ""
                    }
                } label: {
                    Label(store.canReuseRelay && state?.provisioned != true ? "使用已有中继" : "开启远程连接",
                          systemImage: "lock.shield")
                }
                .disabled(requiresCode && access.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        } header: {
            HStack {
                Text("远程连接")
                Spacer()
                if changing { ProgressView().controlSize(.small) }
            }
        } footer: {
            Text(enabled
                 ? "自动模式优先直连。选「仅中继」可测试蜂窝网络或 VPN。"
                 : "首次开启需与电脑直连。外出后可通过系统代理或 VPN 访问，消息端到端加密。")
        }
        .disabled(changing)
        .confirmationDialog("关闭这台电脑的中继？", isPresented: $confirming, titleVisibility: .visible) {
            Button("关闭远程连接", role: .destructive) {
                perform { try await store.configureRelay("", for: id) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("需与电脑直连，关闭后仍可在本地使用。")
        }
        .axError($error)
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        changing = true
        Task { @MainActor in
            defer { changing = false }
            do { try await action() }
            catch { self.error = error.localizedDescription }
        }
    }
}
