import SwiftUI

/// Only shortcut names and the default choice are stored on the phone.
struct VoiceSources: Codable, Equatable {
    static let storageKey = "agentx.voice.sources.v1"
    private(set) var names: [String] = []
    private(set) var preferred: String?

    static func load(_ data: Data) -> VoiceSources {
        guard let saved = try? JSONDecoder().decode(Self.self, from: data),
              saved.names.allSatisfy(VoiceShortcutController.validName),
              Set(saved.names).count == saved.names.count,
              saved.preferred.map({ saved.names.contains($0) }) ?? true else { return Self() }
        return saved
    }

    mutating func select(_ name: String?) {
        if let name, !names.contains(name) { return }
        preferred = name
    }

    mutating func save(_ name: String, replacing old: String?, makeDefault: Bool) {
        guard VoiceShortcutController.validName(name), !names.contains(name) || name == old else { return }
        if let old {
            guard let index = names.firstIndex(of: old) else { return }
            names[index] = name
            if preferred == old { preferred = nil }
        } else {
            names.append(name)
        }
        if makeDefault { preferred = name }
    }

    mutating func remove(_ name: String) {
        names.removeAll { $0 == name }
        if preferred == name { preferred = nil }
    }
}

struct VoiceSettingsView: View {
    @Environment(\.dismiss) private var dismiss
    @Binding var savedSources: Data
    @State private var editing: Edit?
    @State private var error: String?

    private struct Edit: Identifiable {
        let id = UUID()
        let original: String?
    }

    private var sources: VoiceSources { VoiceSources.load(savedSources) }

    var body: some View {
        NavigationStack {
            Form {
                Section("默认语音") {
                    sourceRow(nil)
                    ForEach(sources.names, id: \.self) { name in
                        sourceRow(name)
                            .swipeActions {
                                Button("移除", role: .destructive) {
                                    update { $0.remove(name) }
                                }
                            }
                    }
                }
                .listRowBackground(AXPalette.panel)
                Section {
                    Button { editing = Edit(original: nil) } label: {
                        Label("添加快捷指令", systemImage: "plus.circle")
                    }
                } footer: {
                    Text("如果 AI App 支持快捷指令，可在「快捷指令」中创建语音转文字流程，以文字作为输出，再添加同名指令。AgentX 只接收返回文字，不会传出项目或草稿。")
                }
                .listRowBackground(AXPalette.panel)
            }
            .axPage()
            .navigationTitle("语音来源")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .sheet(item: $editing) { edit in
                VoiceShortcutEditor(original: edit.original, sources: sources) { name, preferred in
                    update { value in
                        if let name {
                            value.save(name, replacing: edit.original, makeDefault: preferred)
                        } else if let original = edit.original {
                            value.remove(original)
                        }
                    }
                }
            }
            .axError($error)
        }
    }

    private func sourceRow(_ name: String?) -> some View {
        let selected = name == sources.preferred
        return HStack(spacing: 8) {
            Button {
                update { $0.select(name) }
            } label: {
                HStack(spacing: 12) {
                    AXSymbol(name: name == nil ? "mic" : "square.stack.3d.up")
                    Text(name ?? "Apple 听写")
                        .font(.body.weight(.medium))
                        .foregroundStyle(AXPalette.ink)
                        .multilineTextAlignment(.leading)
                    Spacer(minLength: 0)
                    if selected {
                        Image(systemName: "checkmark")
                            .foregroundStyle(AXPalette.accent)
                            .fontWeight(.semibold)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(selected ? "默认语音" : "")
            if let name {
                Button { editing = Edit(original: name) } label: {
                    Image(systemName: "pencil")
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("编辑 \(name)")
                .buttonStyle(.borderless)
            }
        }
        .frame(minHeight: 44)
    }

    private func update(_ change: (inout VoiceSources) -> Void) {
        var value = sources
        change(&value)
        do { savedSources = try JSONEncoder().encode(value) }
        catch { self.error = "无法保存语音来源。" }
    }
}

private struct VoiceShortcutEditor: View {
    @Environment(\.dismiss) private var dismiss
    let original: String?
    let sources: VoiceSources
    let apply: (String?, Bool) -> Void
    @State private var name: String
    @State private var preferred: Bool
    @FocusState private var focused: Bool

    init(original: String?, sources: VoiceSources, apply: @escaping (String?, Bool) -> Void) {
        self.original = original
        self.sources = sources
        self.apply = apply
        _name = State(initialValue: original ?? "")
        _preferred = State(initialValue: original != nil && original == sources.preferred)
    }

    private var duplicate: Bool { original != name && sources.names.contains(name) }
    private var valid: Bool { VoiceShortcutController.validName(name) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("快捷指令名称", text: $name)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .focused($focused)
                    Toggle("设为默认语音", isOn: $preferred).tint(AXPalette.blue)
                } footer: {
                    if duplicate {
                        Text("该快捷指令已经添加。").foregroundStyle(AXPalette.danger)
                    } else if !valid && !name.isEmpty {
                        Text("请输入有效的单行名称。").foregroundStyle(AXPalette.danger)
                    } else {
                        Text("名称须和「快捷指令」App 中的一致。")
                    }
                }
                .listRowBackground(AXPalette.panel)
                if original != nil {
                    Button("从 AgentX 移除", role: .destructive) {
                        apply(nil, false)
                        dismiss()
                    }
                    .listRowBackground(AXPalette.panel)
                }
            }
            .navigationTitle(original == nil ? "添加快捷指令" : "编辑快捷指令")
            .navigationBarTitleDisplayMode(.inline)
            .axPage()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") {
                        apply(name, preferred)
                        dismiss()
                    }
                    .disabled(!valid || duplicate)
                }
            }
            .onAppear { focused = true }
        }
    }
}
