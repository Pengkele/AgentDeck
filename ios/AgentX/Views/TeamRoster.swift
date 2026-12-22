import SwiftUI

/// Permissions follow the phase, never the editable job title.
enum TeamStage: CaseIterable, Hashable, Identifiable {
    case lead, supervisor, executor, acceptor, scout, interpreter

    var id: Self { self }
    var title: String {
        switch self {
        case .lead: return "负责人"
        case .supervisor: return "监督人"
        case .executor: return "执行人"
        case .acceptor: return "验收人"
        case .interpreter: return "翻译员"
        case .scout: return "调研员"
        }
    }
    var symbol: String {
        switch self {
        case .lead: return "person.badge.key"
        case .supervisor: return "checkmark.shield"
        case .executor: return "hammer"
        case .acceptor: return "checklist"
        case .interpreter: return "text.bubble"
        case .scout: return "binoculars"
        }
    }
    var phase: String {
        switch self {
        case .lead: return "总体规划"
        case .supervisor: return "方案监督"
        case .executor: return "项目执行"
        case .acceptor: return "独立验收"
        case .interpreter: return "决策解读"
        case .scout: return "前沿调研"
        }
    }
    var scope: String {
        switch self {
        case .lead: return "规划任务、协调分工，首位负责人汇总反馈。"
        case .supervisor: return "审核方案并提出修改意见。"
        case .executor: return "在方案获批后修改项目。"
        case .acceptor: return "按方案核对成果，提出返工意见。"
        case .interpreter: return "把讨论结论、取舍和风险讲清楚，供你拍板。只读，不参与表决。"
        case .scout: return "按调研周期检查项目并提出建议。"
        }
    }

    func limit(extended: Bool) -> Int {
        if extended && self != .interpreter { return 32 }
        switch self {
        case .lead, .scout, .interpreter: return 1
        case .supervisor: return 4
        case .executor: return 8
        case .acceptor: return 0
        }
    }
}

extension Config {
    // Keep a single source of truth. Removing or promoting the first row also
    // updates the legacy lead/scout field, preserving the other members.
    subscript(_ stage: TeamStage) -> [RoleBinding] {
        get {
            switch stage {
            case .lead: return [lead] + (coLeads ?? [])
            case .supervisor: return supervisors
            case .executor: return executors
            case .acceptor: return acceptors ?? []
            case .interpreter: return [interpreter ?? lead.toolSettings]
            case .scout: return [scout] + (additionalScouts ?? [])
            }
        }
        set {
            guard stage == .acceptor || !newValue.isEmpty else { return }
            switch stage {
            case .lead:
                if let first = newValue.first { lead = first }
                coLeads = Array(newValue.dropFirst())
            case .supervisor: supervisors = newValue
            case .executor: executors = newValue
            case .acceptor: acceptors = newValue
            case .interpreter: interpreter = newValue.first
            case .scout:
                if let first = newValue.first { scout = first }
                additionalScouts = Array(newValue.dropFirst())
            }
        }
    }
}

extension RoleBinding {
    var toolSettings: RoleBinding {
        RoleBinding(harness: harness, model: model, effort: effort)
    }

    func displayName(stage: TeamStage, index: Int) -> String {
        if let title, !title.trimmed.isEmpty { return title }
        if stage == .lead && index == 0 { return "主负责人" }
        return "\(stage.title) \(index + 1)"
    }
}

/// Only one group expands at a time. The count menu is always accessible,
/// including when a project has dozens of agents in each phase.
struct TeamRoster: View {
    let stage: TeamStage
    let state: Snapshot
    let limit: Int
    let fallback: RoleBinding
    @Binding var members: [RoleBinding]
    @Binding var expanded: TeamStage?
    let edit: (Int) -> Void
    @State private var reduction: Int?

    private var minimum: Int { stage == .acceptor ? 0 : 1 }
    private var unavailable: Bool {
        members.contains { state.harness($0.harness)?.canRun != true }
    }
    private var summary: String {
        guard let first = members.first else { return "沿用监督人" }
        if unavailable { return "有工具不可用" }
        var labels: [String] = []
        for member in members {
            let name = member.title?.trimmed ?? ""
            let label = name.isEmpty ? state.harnessName(member.harness) : name
            if !label.isEmpty && !labels.contains(label) { labels.append(label) }
        }
        if labels.isEmpty { return "未选择工具" }
        if members.count == 1 {
            if first.title?.trimmed.isEmpty == false {
                return "\(labels[0]) · \(state.harnessName(first.harness))"
            }
            let model = first.model.isEmpty ? "默认模型" : first.model
            let effort = first.effort.isEmpty ? "" : " · \(effortName(first.effort))"
            return "\(labels[0]) · \(model)\(effort)"
        }
        return labels.joined(separator: " · ")
    }

    var body: some View {
        HStack(spacing: 10) {
            Button(action: open) {
                HStack(spacing: 10) {
                    AXSymbol(name: stage.symbol)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(stage.title)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(AXPalette.ink)
                        Text(summary)
                            .font(.caption)
                            .foregroundStyle(unavailable ? AXPalette.caution : AXPalette.muted)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 1)
                    Image(systemName: expanded == stage ? "chevron.down" : "chevron.right")
                        .font(.caption2.bold())
                        .foregroundStyle(AXPalette.muted)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if limit > 1 {
                countMenu.layoutPriority(1)
            }
        }
        .padding(.vertical, 4)

        if expanded == stage {
            ForEach(Array(members.enumerated()), id: \.offset) { index, member in
                memberRow(member, at: index)
            }
            .onMove { indices, target in
                members.move(fromOffsets: indices, toOffset: target)
            }
        }
    }

    private var countMenu: some View {
        Menu {
            Picker(stage.title + "人数", selection: Binding(get: { members.count }, set: resize)) {
                if minimum == 0 { Text("沿用监督人").tag(0) }
                ForEach(1...limit, id: \.self) { value in
                    Text("\(value) 人").tag(value)
                }
            }
            .pickerStyle(.inline)
        } label: {
            HStack(spacing: 5) {
                Text(members.isEmpty ? "独立设置" : "\(members.count) 人")
                    .font(.subheadline.weight(.medium))
                    .monospacedDigit()
                Image(systemName: "chevron.up.chevron.down").font(.caption2)
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 7)
            .background(AXPalette.accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
            .frame(minHeight: 44)
        }
        .buttonStyle(.borderless)
        .accessibilityLabel(stage.title + "人数")
        .accessibilityValue(members.isEmpty ? "沿用监督人" : "\(members.count) 人")
        .confirmationDialog(
            "调整\(stage.title)人数？",
            isPresented: Binding(get: { reduction != nil }, set: { if !$0 { reduction = nil } }),
            titleVisibility: .visible,
            presenting: reduction
        ) { count in
            Button(count == 0 ? "改为沿用监督人" : "保留前 \(count) 人", role: .destructive) {
                members = Array(members.prefix(count))
                if expanded == stage { expanded = nil }
            }
            Button("取消", role: .cancel) {}
        } message: { count in
            Text("将移除 \(members.count - count) 名成员及其岗位设置。")
        }
    }

    private func open() {
        if members.count <= 1 {
            edit(0)
        } else {
            expanded = expanded == stage ? nil : stage
        }
    }

    private func resize(_ count: Int) {
        guard (minimum...limit).contains(count), count != members.count else { return }
        if count < members.count {
            reduction = count
        } else {
            let template = (members.last ?? fallback).toolSettings
            let additions = Array(repeating: template, count: count - members.count)
            members.append(contentsOf: additions)
            expanded = count > 1 ? stage : nil
        }
    }

    private func memberRow(_ member: RoleBinding, at index: Int) -> some View {
        Button { edit(index) } label: {
            HStack(spacing: 12) {
                Text("\(index + 1)")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(AXPalette.muted)
                    .frame(minWidth: 20)
                VStack(alignment: .leading, spacing: 4) {
                    Text(member.displayName(stage: stage, index: index))
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(AXPalette.ink)
                    let tool = state.harness(member.harness)
                    if let tool, tool.canRun {
                        let model = member.model.isEmpty ? "默认模型" : member.model
                        let effort = member.effort.isEmpty ? "" : " · \(effortName(member.effort))"
                        Text("\(tool.name) · \(model)\(effort)")
                            .font(.caption)
                            .foregroundStyle(AXPalette.muted)
                    } else {
                        Text("工具不可用").font(.caption).foregroundStyle(AXPalette.caution)
                    }
                }
                .lineLimit(2)
                .multilineTextAlignment(.leading)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right").font(.caption2).foregroundStyle(AXPalette.muted)
            }
            .padding(.vertical, 4)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .swipeActions(edge: .trailing) {
            if members.count > minimum {
                Button("移除", role: .destructive) { remove(index) }
            }
        }
        .swipeActions(edge: .leading) {
            if index > 0 { Button("置顶") { promote(index) }.tint(AXPalette.blue) }
        }
        .contextMenu {
            if index > 0 { Button("移至首位") { promote(index) } }
            if members.count < limit {
                Button("复制岗位") {
                    if members.count < limit { members.append(member) }
                }
            }
            if members.count > minimum {
                Button("移除", role: .destructive) { remove(index) }
            }
        }
    }

    private func remove(_ index: Int) {
        var group = members
        guard group.indices.contains(index), group.count > minimum else { return }
        group.remove(at: index)
        members = group
        if group.count <= 1 { expanded = nil }
    }

    private func promote(_ index: Int) {
        var group = members
        guard group.indices.contains(index) else { return }
        let promoted = group.remove(at: index)
        group.insert(promoted, at: 0)
        members = group
    }
}
