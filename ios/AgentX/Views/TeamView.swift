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

private struct RoleSelection: Identifiable {
    let id = UUID()
    let stage: TeamStage
    let index: Int?
    let initial: RoleBinding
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

    func availableSlots(extended: Bool) -> [TeamStage: Int] {
        var result: [TeamStage: Int] = [:]
        for stage in TeamStage.allCases {
            let remaining = stage.limit(extended: extended) - self[stage].count
            if remaining > 0 { result[stage] = remaining }
        }
        return result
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
    @State private var editing: RoleSelection?
    @State private var expanded: TeamStage?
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
    private var extended: Bool { (state.teamVersion ?? 1) >= 2 }
    private var canSave: Bool {
        guard !busy, store.canWrite, validDuration, project.config == original else { return false }
        if let git = config.gitDelivery {
            guard (state.gitVersion ?? 0) >= 1, git.repository == project.gitRepository,
                  GitPolicy.modes.contains(git.mode) else { return false }
        }
        for stage in TeamStage.allCases {
            let members = config[stage]
            guard (stage == .acceptor || !members.isEmpty),
                  members.count <= stage.limit(extended: extended),
                  members.allSatisfy({ state.harness($0.harness)?.canRun == true }) else { return false }
        }
        return true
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
                        expanded = nil
                    }
                } header: { Text("其他设备已更新团队") }
            }
            members
                .listRowBackground(AXPalette.panel)
            if (state.gitVersion ?? 0) >= 1 {
                deliverySettings.listRowBackground(AXPalette.panel)
            }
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
            RoleEditor(role: role, state: state, slots: config.availableSlots(extended: extended)) { stage, member, count in
                var group = config[stage]
                if let index = role.index {
                    guard group.indices.contains(index) else { return }
                    group[index] = member
                } else {
                    guard count > 0, count + group.count <= stage.limit(extended: extended) else { return }
                    group.append(contentsOf: Array(repeating: member, count: count))
                    expanded = group.count > 1 ? stage : nil
                }
                config[stage] = group
            }
        }
        .axError($error)
    }

    private var members: some View {
        Section {
            roster(.lead)
            roster(.supervisor)
            roster(.executor)
            if extended {
                roster(.acceptor)
                roster(.scout)
                if (state.teamVersion ?? 1) >= 3 { roster(.interpreter) }
                let available = config.availableSlots(extended: true)
                Button {
                    let preferred: [TeamStage] = [.executor, .supervisor, .acceptor, .scout, .lead]
                    guard let stage = preferred.first(where: { available[$0] != nil }) else { return }
                    editing = RoleSelection(stage: stage, index: nil, initial: config.lead.toolSettings)
                } label: {
                    Label("添加自定义岗位", systemImage: "person.badge.plus")
                }
                .disabled(available.isEmpty)
            }
        } header: {
            Text(project.name).textCase(nil)
        } footer: {
            if !extended { Text("升级 Windows 服务后可设置独立验收和自定义岗位。") }
            if state.tasks.contains(where: { $0.projectId == project.id && !$0.closed }) {
                Text("分工变更将在下一轮生效，Git 设置仅用于新任务。")
            }
        }
    }

    private var deliverySettings: some View {
        Section {
            if let repo = project.gitRepository {
                Toggle("自动交付", isOn: Binding(
                    get: { config.gitDelivery != nil },
                    set: { enabled in
                        config.gitDelivery = enabled ? GitPolicy(repository: repo, mode: "merge") : nil
                    }
                ))
                if let git = config.gitDelivery {
                    if git.repository != repo {
                        Text("仓库地址已改变，请关闭后重新开启。").foregroundStyle(AXPalette.caution)
                    } else {
                        Picker("交付到", selection: Binding(
                            get: { config.gitDelivery?.mode ?? "merge" },
                            set: { config.gitDelivery = GitPolicy(repository: repo, mode: $0) }
                        )) {
                            ForEach(GitPolicy.modes, id: \.self) { mode in
                                Text(GitPolicy.title(mode)).tag(mode)
                            }
                        }
                        Text(verbatim: repo + " · dev").font(.footnote).foregroundStyle(AXPalette.muted)
                    }
                }
            } else if config.gitDelivery != nil {
                Button("原仓库已不可用，关闭交付") { config.gitDelivery = nil }
            } else {
                Text("需要 GitHub HTTPS 格式的 origin。")
                    .font(.footnote).foregroundStyle(AXPalette.muted)
            }
        } header: {
            Text("Git 交付").textCase(nil)
        } footer: {
            if config.gitDelivery != nil {
                Text("从远端 dev 创建独立副本，全部检查通过后交付。保留原目录，不自动发布。")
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
            if !extended { roster(.scout) }
        } header: {
            Text("前沿调研")
        } footer: {
            if config.schedule.unit != "off" {
                Text("调研员会定期检查项目并提出建议，消耗所选模型的用量。立案后仍需你批准。")
            }
        }
    }

    private func roster(_ stage: TeamStage) -> some View {
        let fallback = stage == .acceptor ? config.supervisors.first ?? config.lead : config.lead
        return TeamRoster(
            stage: stage, state: state, limit: stage.limit(extended: extended), fallback: fallback,
            members: Binding(get: { config[stage] }, set: { config[stage] = $0 }),
            expanded: $expanded
        ) { index in
            let group = config[stage]
            if group.indices.contains(index) {
                editing = RoleSelection(stage: stage, index: index, initial: group[index])
            } else if stage == .acceptor && group.isEmpty {
                editing = RoleSelection(stage: stage, index: nil, initial: fallback.toolSettings)
            }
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

func effortName(_ value: String) -> String {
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
    let role: RoleSelection
    let state: Snapshot
    let slots: [TeamStage: Int]
    let apply: (TeamStage, RoleBinding, Int) -> Void
    @State private var member: RoleBinding
    @State private var custom: Bool
    @State private var stage: TeamStage
    @State private var copies = 1
    @State private var title: String
    @State private var instructions: String

    init(role: RoleSelection, state: Snapshot, slots: [TeamStage: Int],
         apply: @escaping (TeamStage, RoleBinding, Int) -> Void) {
        self.role = role
        self.state = state
        self.slots = slots
        self.apply = apply
        let initial = role.initial
        _stage = State(initialValue: role.stage)
        _title = State(initialValue: initial.title ?? "")
        _instructions = State(initialValue: initial.instructions ?? "")
        _member = State(initialValue: initial)
        let known = state.harness(initial.harness)?.models.contains { $0.id == initial.model }
        _custom = State(initialValue: !initial.model.isEmpty && known != true)
    }

    private var extended: Bool { (state.teamVersion ?? 1) >= 2 }
    private var adding: Bool { role.index == nil }
    private var capacity: Int { max(1, slots[stage] ?? 1) }
    private var validTitle: Bool {
        validText(title, limit: 40, multiline: false)
    }
    private var validInstructions: Bool {
        validText(instructions, limit: 1000, multiline: true)
    }
    private func validText(_ text: String, limit: Int, multiline: Bool) -> Bool {
        // Match the server's code-point count and single-line printable rule.
        guard text.unicodeScalars.count <= limit else { return false }
        return text.unicodeScalars.allSatisfy { scalar in
            if scalar == " " { return true }
            if multiline && (scalar == "\r" || scalar == "\n" || scalar == "\t") { return true }
            switch scalar.properties.generalCategory {
            case .control, .format, .surrogate, .privateUse, .unassigned,
                 .spaceSeparator, .lineSeparator, .paragraphSeparator:
                return false
            default: return true
            }
        }
    }
    private var canApply: Bool {
        guard tool?.canRun == true, validName else { return false }
        guard extended else { return !adding }
        return validTitle && validInstructions && (!adding || copies <= (slots[stage] ?? 0))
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
                if extended { responsibilities }
                Section("电脑上的工具") {
                    ForEach(state.harnesses) { harness in
                        Button {
                            guard harness.id != member.harness else { return }
                            member.harness = harness.id
                            member.model = ""
                            member.effort = ""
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
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle(adding ? "添加岗位" : stage.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") {
                        if !choices.contains(member.effort) { member.effort = "" }
                        if extended {
                            member.title = title.trimmed.isEmpty ? nil : title.trimmed
                            member.instructions = instructions.trimmed.isEmpty ? nil : instructions.trimmed
                        }
                        apply(stage, member, adding ? copies : 1)
                        dismiss()
                    }
                    .disabled(!canApply)
                }
            }
        }
    }

    private var responsibilities: some View {
        Section {
            if adding {
                Picker("参与阶段", selection: $stage) {
                    ForEach(TeamStage.allCases.filter { $0 != .interpreter }) { option in
                        Text(option.phase).tag(option).disabled(slots[option] == nil)
                    }
                }
                .onChange(of: stage) { copies = 1 }
                Picker("人数", selection: $copies) {
                    ForEach(1...capacity, id: \.self) { count in
                        Text("\(count) 人").tag(count)
                    }
                }
            }
            TextField("岗位名称（默认\(stage.title)）", text: $title)
                .autocorrectionDisabled()
            TextField("工作说明（选填）", text: $instructions, axis: .vertical)
                .lineLimit(2...8)
        } footer: {
            if !validTitle {
                Text("岗位名最多 40 个字符，请移除换行和控制字符。")
                    .foregroundStyle(AXPalette.danger)
            } else if !validInstructions {
                Text("工作说明最多 1000 个字符，可换行或使用制表符。")
                    .foregroundStyle(AXPalette.danger)
            } else {
                Text(stage.scope)
            }
        }
    }
}
