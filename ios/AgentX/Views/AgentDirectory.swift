import SwiftUI

struct AgentDirectory: View {
    @ObservedObject var feed: TeamFeed
    @Environment(\.dismiss) private var dismiss
    @State private var selected: String
    @State private var expanded = Set<String>()

    init(feed: TeamFeed, initial: String) {
        self.feed = feed
        _selected = State(initialValue: initial)
    }

    private var groups: [MemberGroup] {
        MemberGroup.chart(feed.team?.members ?? [])
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                filters
                if !feed.live {
                    Label("上次同步的成员状态", systemImage: "clock.arrow.circlepath")
                        .font(.footnote)
                        .foregroundStyle(AXPalette.muted)
                        .padding(.bottom, 8)
                }
                members
            }
            .axPage()
            .navigationTitle("团队成员")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private var members: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(groups.filter { selected == "all" || selected == $0.role }) { group in
                        HStack {
                            Text(group.label).font(.headline)
                            Text("\(group.members.count) 人")
                                .font(.subheadline).foregroundStyle(AXPalette.muted)
                            Spacer()
                            if group.members.count > 1 && group.members.contains(where: { $0.state == "done" }) {
                                Text("\(group.finished) 人已完成")
                                    .font(.caption).foregroundStyle(AXPalette.success)
                            }
                        }
                        .padding(.top, 4)
                        .accessibilityAddTraits(.isHeader)

                        ForEach(group.members) { member in
                            let open = Binding<Bool>(
                                get: { expanded.contains(member.id) },
                                set: { show in
                                    if show { expanded.insert(member.id) }
                                    else { expanded.remove(member.id) }
                                }
                            )
                            MemberTile(member: member, live: feed.live, expanded: open)
                                .id(member.id)
                        }
                    }
                    Text("昵称只在本任务内使用。耗时和调用次数按本轮统计，Token 为本任务累计上报值。")
                        .font(.footnote)
                        .foregroundStyle(AXPalette.muted)
                        .padding(.vertical, 6)
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 30)
            }
            .id(selected)
            .task(id: selected) {
                // On entry only. Do not pull the user away from a member
                // they are inspecting when another seat starts working.
                guard let group = groups.first(where: { $0.id == selected }),
                      let focus = group.focus, group.members.count > 3,
                      focus.number > 2 else { return }
                await Task.yield()
                guard !Task.isCancelled else { return }
                reader.scrollTo(focus.id, anchor: .center)
            }
        }
    }

    private var filters: some View {
        ScrollViewReader { reader in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 5) {
                    filter("全部", role: "all")
                    ForEach(groups) { group in filter(group.label, role: group.role) }
                }
                .padding(.horizontal, 14).padding(.vertical, 10)
            }
            .onAppear { reader.scrollTo(selected, anchor: .center) }
            .onChange(of: selected) { _, next in
                withAnimation(.easeOut(duration: 0.2)) { reader.scrollTo(next, anchor: .center) }
            }
        }
    }

    private func filter(_ text: String, role: String) -> some View {
        Button { selected = role } label: {
            Text(text)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(selected == role ? Color.white : AXPalette.ink)
                .padding(.horizontal, 9).frame(minWidth: 44, minHeight: 36)
                .background(selected == role ? AXPalette.blue : AXPalette.panel, in: Capsule())
                .padding(.vertical, 4)
                .contentShape(Rectangle())
        }
        .id(role)
        .accessibilityAddTraits(selected == role ? .isSelected : [])
    }
}

private struct MemberTile: View {
    let member: AgentMember
    let live: Bool
    @Binding var expanded: Bool

    private var role: String {
        member.title.isEmpty ? "\(member.job) \(member.number)" : member.title
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            Button { expanded.toggle() } label: {
                HStack(spacing: 11) {
                    member.portrait(67, live: live)
                        .background(member.stateColor.opacity(0.06), in: Circle())
                    VStack(alignment: .leading, spacing: 6) {
                        Text(member.displayName)
                            .foregroundStyle(AXPalette.ink)
                            .font(.headline)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(role)
                            .font(.subheadline)
                            .foregroundStyle(AXPalette.muted)
                    }
                    Spacer(minLength: 0)
                    VStack(alignment: .trailing, spacing: 7) {
                        Label(live || member.state != "working" ? member.statusText : "上次工作中",
                              systemImage: member.stateIcon)
                            .foregroundStyle(live ? member.stateColor : AXPalette.muted)
                            .font(.caption.weight(.semibold))
                        if member.calls > 0 || (member.state == "working" && live) {
                            AgentClockLabel(member: member, live: live)
                                .font(.caption).foregroundStyle(AXPalette.muted)
                        }
                    }
                    .layoutPriority(1)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(expanded ? "收起详情" : "展开详情")

            if !member.detail.isEmpty {
                Text(member.detail)
                    .font(.subheadline)
                    .foregroundStyle(AXPalette.ink)
                    .lineLimit(expanded ? nil : 3)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if let check = member.reviewLabel, let passed = member.passedChecks, let total = member.totalChecks {
                HStack(spacing: 8) {
                    ProgressView(value: Double(passed), total: Double(total))
                        .tint(passed == total ? AXPalette.success : AXPalette.caution)
                    Text(check)
                        .font(.caption.weight(.medium)).monospacedDigit()
                        .foregroundStyle(AXPalette.muted)
                }
            }

            DisclosureGroup(isExpanded: $expanded) {
                VStack(spacing: 10) {
                    Divider()
                    if let category = member.nameCategory {
                        LabeledContent("昵称类别", value: category)
                    }
                    LabeledContent("岗位", value: "\(member.job) \(member.number)")
                    LabeledContent("模型", value: member.model.isEmpty ? "工具默认" : member.model)
                    LabeledContent("思考强度", value: member.effortLabel)
                    if member.state != "unknown" {
                        LabeledContent("本轮已结束调用", value: "\(member.calls) 次")
                    }
                    LabeledContent("累计 Token", value: member.tokens?.formatted() ?? "未上报")
                    if let time = member.updatedAt {
                        LabeledContent("最近更新") {
                            Text(Date(timeIntervalSince1970: Double(time)),
                                 format: .dateTime.month().day().hour().minute().second())
                        }
                    }
                }
                .font(.subheadline)
                .padding(.top, 7)
            } label: {
                HStack(spacing: 7) {
                    Text(member.tool)
                    Spacer()
                    if !member.step.isEmpty { Text(member.stage).lineLimit(1) }
                }
                .font(.caption.weight(.medium))
                .foregroundStyle(AXPalette.muted)
            }
        }
        .axPanel()
    }
}
