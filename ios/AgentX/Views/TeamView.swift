import SwiftUI

struct TeamView: View {
    @EnvironmentObject private var store: AgentStore
    let projectID: String

    var body: some View {
        if let state = store.snapshot, let project = state.project(projectID) {
            TeamEditor(project: project, state: state)
        } else {
            ContentUnavailableView("项目已离线", systemImage: "folder.badge.questionmark")
        }
    }
}

private enum Role: Hashable, Identifiable {
    case lead, supervisor(Int), executor(Int), scout

    var id: Self { self }

    var symbol: String {
        switch self {
        case .lead: return "person.badge.key"
        case .supervisor: return "checkmark.shield"
        case .executor: return "hammer"
        case .scout: return "binoculars"
        }
    }

    var title: String {
        switch self {
        case .lead: return "负责人"
        case .supervisor(let index): return "监督 \(index + 1)"
        case .executor(let index): return "执行 \(index + 1)"
        case .scout: return "调研员"
        }
    }
}

private extension Config {
    static func initial(for project: Project, state: Snapshot) -> Config {
        if let saved = project.config { return saved }
        let available = state.harnesses.filter(\.canRun)
        let first = available.first { project.harnesses.contains($0.id) } ?? available.first
        let lead = RoleBinding(harness: first?.id ?? "", model: "", effort: "")
        // Use separate sessions of the same harness initially. Sending project
        // context to another provider is an explicit choice in the role editor.
        return Config(
            lead: lead, supervisors: [lead], executors: [lead], scout: lead,
            minutes: 60, schedule: Schedule(unit: "off", every: 1)
        )
    }

    subscript(_ role: Role) -> RoleBinding {
        get {
            switch role {
            case .lead: return lead
            case .supervisor(let index): return supervisors[index]
            case .executor(let index): return executors[index]
            case .scout: return scout
            }
        }
        set {
            switch role {
            case .lead: lead = newValue
            case .supervisor(let index): supervisors[index] = newValue
            case .executor(let index): executors[index] = newValue
            case .scout: scout = newValue
            }
        }
    }
}

private struct TeamEditor: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let project: Project
    let state: Snapshot
    @State private var original: Config?
    @State private var config: Config
    @State private var minutes: String
    @State private var editing: Role?
    @State private var error: String?
    @State private var busy = false

    init(project: Project, state: Snapshot) {
        self.project = project
        self.state = state
        let value = Config.initial(for: project, state: state)
        _original = State(initialValue: project.config)
        _config = State(initialValue: value)
        _minutes = State(initialValue: String(value.minutes))
    }

    private var validDuration: Bool { (1...1440).contains(Int(minutes) ?? 0) }
    private var canSave: Bool {
        let members = [config.lead, config.scout] + config.supervisors + config.executors
        return !busy && store.canWrite && validDuration && project.config == original
            && members.allSatisfy { state.harness($0.harness)?.canRun == true }
    }

    var body: some View {
        Form {
            if !store.canWrite {
                ConnectionNote()
                    .listRowInsets(EdgeInsets())
            }
            if !state.harnesses.contains(where: \.canRun) {
                Text("这台电脑暂时没有可用的工具，请在设备页查看状态。")
                    .font(.callout)
                    .foregroundStyle(AXPalette.caution)
            }
            if !busy && project.config != original {
                Section {
                    Button("重新加载配置") {
                        original = project.config
                        config = Config.initial(for: project, state: state)
                        minutes = String(config.minutes)
                    }
                } header: { Text("其他设备已更新团队") }
            }
            members
                .listRowBackground(AXPalette.panel)
            Section("运行时限") {
                HStack {
                    Text("每轮")
                    Spacer()
                    TextField("1–1440", text: $minutes)
                        .keyboardType(.numberPad)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .foregroundStyle(validDuration ? AXPalette.ink : AXPalette.danger)
                        .frame(maxWidth: 110)
                    Text("分钟").foregroundStyle(AXPalette.muted)
                }
                if !validDuration {
                    Text("请输入 1 至 1440 分钟。")
                        .font(.footnote)
                        .foregroundStyle(AXPalette.danger)
                }
            }
            .listRowBackground(AXPalette.panel)
            research
                .listRowBackground(AXPalette.panel)
        }
        .disabled(busy)
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle("团队与调研")
        .navigationBarTitleDisplayMode(.inline)
        .axPage()
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                if busy {
                    ProgressView()
                } else {
                    Button("保存", action: save).disabled(!canSave)
                }
            }
        }
        .sheet(item: $editing) { role in
            RoleEditor(role: role, initial: config[role], state: state) { member in
                config[role] = member
            }
        }
        .axError($error)
    }

    private var members: some View {
        Section {
            row(.lead)
            ForEach(config.supervisors.indices, id: \.self) { index in
                row(.supervisor(index))
                    .swipeActions {
                        if config.supervisors.count > 1 {
                            Button("移除", role: .destructive) { config.supervisors.remove(at: index) }
                        }
                    }
            }
            ForEach(config.executors.indices, id: \.self) { index in
                row(.executor(index))
                    .swipeActions {
                        if config.executors.count > 1 {
                            Button("移除", role: .destructive) { config.executors.remove(at: index) }
                        }
                    }
            }
            Menu {
                Button("添加监督") {
                    config.supervisors.append(config.supervisors.last ?? config.lead)
                }.disabled(config.supervisors.count >= 4)
                Button("添加执行") {
                    config.executors.append(config.executors.last ?? config.lead)
                }.disabled(config.executors.count >= 8)
                if config.supervisors.count > 1 {
                    Button("移除最后一名监督", role: .destructive) { config.supervisors.removeLast() }
                }
                if config.executors.count > 1 {
                    Button("移除最后一名执行", role: .destructive) { config.executors.removeLast() }
                }
            } label: {
                Label("调整人数", systemImage: "person.2")
            }
        } header: {
            Text(project.name).textCase(nil)
        } footer: {
            if state.tasks.contains(where: { $0.projectId == project.id && !$0.closed }) {
                Text("变更将在下一轮生效。")
            }
        }
    }

    private var research: some View {
        Section {
            Picker("调研周期", selection: $config.schedule.unit) {
                ForEach(Schedule.units, id: \.self) { unit in
                    Text(unit == "month" ? "月" : Schedule.title(unit)).tag(unit)
                }
            }
            if config.schedule.unit != "off" {
                Stepper(config.schedule.summary, value: $config.schedule.every, in: 1...99)
            }
            row(.scout)
        } header: {
            Text("前沿调研")
        } footer: {
            if config.schedule.unit != "off" {
                Text("调研员会定期检查项目并提出建议，消耗所选模型的用量。立案后仍需你批准。")
            }
        }
    }

    private func row(_ role: Role) -> some View {
        let member = config[role]
        let tool = state.harness(member.harness)
        let model = member.model.isEmpty ? "默认模型" : member.model
        let details = member.effort.isEmpty ? model : "\(model) · \(effortName(member.effort))"
        return Button { editing = role } label: {
            HStack(spacing: 12) {
                AXSymbol(name: role.symbol)
                Text(role.title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(AXPalette.ink)
                    .layoutPriority(1)
                Spacer(minLength: 1)
                VStack(alignment: .trailing, spacing: 4) {
                    Text(tool?.name ?? "未选择")
                        .font(.subheadline.weight(.medium))
                    if tool?.canRun == true {
                        Text(details).font(.caption).foregroundStyle(AXPalette.muted)
                    } else {
                        Text("不可用").font(.caption).foregroundStyle(AXPalette.danger)
                    }
                }
                .lineLimit(2)
                .multilineTextAlignment(.trailing)
                .truncationMode(.middle)
                Image(systemName: "chevron.right")
                    .font(.caption2.bold())
                    .foregroundStyle(AXPalette.muted)
            }
            .padding(.vertical, 3)
            .contentShape(Rectangle())
        }
    }

    private func save() {
        guard canSave, let duration = Int(minutes) else { return }
        busy = true
        config.minutes = duration
        Task {
            defer { busy = false }
            do {
                try await store.save(config, projectID: project.id)
                dismiss()
            } catch { self.error = error.localizedDescription }
        }
    }
}

private func effortName(_ value: String) -> String {
    switch value {
    case "": return "跟随默认"
    case "none": return "关闭"
    case "minimal": return "最少"
    case "low": return "低"
    case "medium": return "中"
    case "high": return "高"
    case "xhigh": return "很高"
    case "max": return "最高"
    case "ultra": return "超高"
    case "persistent": return "持续"
    default: return value
    }
}

private struct RoleEditor: View {
    @Environment(\.dismiss) private var dismiss
    let role: Role
    let state: Snapshot
    let apply: (RoleBinding) -> Void
    @State private var member: RoleBinding
    @State private var custom: Bool

    init(role: Role, initial: RoleBinding, state: Snapshot, apply: @escaping (RoleBinding) -> Void) {
        self.role = role
        self.state = state
        self.apply = apply
        _member = State(initialValue: initial)
        let known = state.harness(initial.harness)?.models.contains { $0.id == initial.model }
        _custom = State(initialValue: !initial.model.isEmpty && known != true)
    }

    private var tool: Harness? { state.harness(member.harness) }
    private var choices: [String] {
        tool?.models.first { $0.id == member.model }?.efforts ?? tool?.efforts ?? []
    }
    private var validName: Bool {
        if !custom { return true }
        let id = member.model
        if ["sk-", "github_pat_", "ghp_", "aiza"].contains(where: { id.lowercased().hasPrefix($0) }) {
            return false
        }
        return !id.contains("..") && !id.contains("//")
            && id.range(of: #"^[A-Za-z0-9][A-Za-z0-9_./:\[\]-]{0,159}$"#, options: .regularExpression) != nil
    }
    private var selection: Binding<String> {
        Binding(get: { custom ? "#custom" : member.model }) { id in
            custom = id == "#custom"
            member.model = custom ? "" : id
            member.effort = ""
        }
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("电脑上的工具") {
                    ForEach(state.harnesses) { harness in
                        Button {
                            guard harness.id != member.harness else { return }
                            member = RoleBinding(harness: harness.id, model: "", effort: "")
                            custom = false
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 5) {
                                    Text(harness.name)
                                        .foregroundStyle(AXPalette.ink)
                                    Text(harness.canRun ? harness.auth : harness.reason)
                                        .font(.caption)
                                        .foregroundStyle(AXPalette.muted)
                                }
                                Spacer()
                                if member.harness == harness.id {
                                    Image(systemName: "checkmark").fontWeight(.semibold)
                                }
                            }
                            .contentShape(Rectangle())
                        }
                        .disabled(!harness.canRun)
                    }
                }
                if let tool, tool.canRun {
                    Section {
                        Picker("模型", selection: selection) {
                            Text("本机默认").tag("")
                            ForEach(tool.models) { model in Text(model.id).tag(model.id) }
                            Text("自定义模型 ID").tag("#custom")
                        }
                        .pickerStyle(.navigationLink)
                        if custom {
                            TextField("模型 ID 或 API 别名", text: $member.model)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                                .onChange(of: member.model) {
                                    if !choices.contains(member.effort) { member.effort = "" }
                                }
                            if !validName && !member.model.isEmpty {
                                Text("请输入模型 ID，最长 160 个字符。无需填写密钥。")
                                    .font(.footnote)
                                    .foregroundStyle(AXPalette.danger)
                            }
                        }
                        if !choices.isEmpty {
                            Picker("思考强度", selection: $member.effort) {
                                Text(effortName("")).tag("")
                                ForEach(choices, id: \.self) { value in
                                    Text(effortName(value)).tag(value)
                                }
                            }
                        }
                    }
                }
            }
            .axPage()
            .navigationTitle(role.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") {
                        if !choices.contains(member.effort) { member.effort = "" }
                        apply(member)
                        dismiss()
                    }
                    .disabled(tool?.canRun != true || !validName)
                }
            }
        }
    }
}
