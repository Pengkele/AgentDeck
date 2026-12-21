import SwiftUI

struct DecisionView: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let itemID: String
    @State private var revising: WorkItem?
    @State private var cancelling: WorkItem?
    @State private var busy = false
    @State private var error: String?

    private var item: WorkItem? { store.snapshot?.tasks.first { $0.id == itemID } }

    var body: some View {
        Group {
            if let item {
                ScrollView {
                    VStack(alignment: .leading, spacing: 20) {
                        ConnectionNote()
                        heading(item)
                        if let activity = item.activity {
                            AgentProgress(activity: activity).axPanel()
                        }
                        if !item.report.trimmed.isEmpty {
                            content(item.phase == "failed" ? "中断原因" : "负责人反馈", value: item.report)
                        }
                        if !item.plan.trimmed.isEmpty {
                            if item.report.trimmed.isEmpty {
                                content("负责人方案", value: item.plan)
                            } else {
                                DisclosureGroup("查看方案") {
                                    bodyText(item.plan)
                                        .padding(.top, 10)
                                }
                                .axPanel()
                            }
                        }
                        if item.plan.isEmpty && item.report.isEmpty && !item.closed && item.activity == nil {
                            Label(item.status, systemImage: "clock")
                                .foregroundStyle(AXPalette.muted)
                                .axPanel()
                        }
                        TaskUsagePanel(item: item)
                    }
                    .padding(18)
                }
                .safeAreaInset(edge: .bottom, spacing: 0) {
                    if item.needsAction { actions(item) }
                }
                .toolbar {
                    #if SHARED_WIDGETS || (DEBUG && targetEnvironment(simulator))
                    ToolbarItem(placement: .topBarTrailing) {
                        let pinned = store.pinnedTaskID == item.id
                        Button {
                            store.toggleWidgetPin(item.id)
                        } label: {
                            Image(systemName: pinned ? "pin.fill" : "pin")
                        }
                        .accessibilityLabel(pinned ? "取消固定到小组件" : "固定到小组件")
                    }
                    #endif
                    if !item.closed {
                        ToolbarItem(placement: .topBarTrailing) {
                            Menu {
                                Button("取消任务", systemImage: "stop.circle", role: .destructive) {
                                    cancelling = item
                                }
                                .disabled(!store.canWrite || busy)
                            } label: {
                                Image(systemName: "ellipsis.circle")
                            }
                            .accessibilityLabel("任务操作")
                        }
                    }
                }
            } else if store.isRefreshing {
                ProgressView()
            } else {
                ContentUnavailableView("未找到任务", systemImage: "doc.questionmark")
            }
        }
        .axPage()
        .navigationTitle(store.snapshot?.project(item?.projectId ?? "")?.name ?? "任务")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { try? await store.refresh() }
        .confirmationDialog(
            "确认取消任务？",
            isPresented: Binding(get: { cancelling != nil }, set: { if !$0 { cancelling = nil } }),
            titleVisibility: .visible,
            presenting: cancelling
        ) { captured in
            Button("取消任务", role: .destructive) { submit(captured, action: "cancel") }
            Button("保留", role: .cancel) {}
        } message: { _ in
            Text("将停止后续工作，已写入的改动会保留。")
        }
        .sheet(item: $revising) { captured in
            RevisionView(item: captured)
        }
        .axError($error)
    }

    private func heading(_ item: WorkItem) -> some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack {
                StatusPill(item.status, color: item.statusColor)
                Text("第 \(item.round) 轮")
                Spacer(minLength: 4)
                Text(item.date, format: .dateTime.month().day().hour().minute())
            }
            .font(.caption)
            .foregroundStyle(AXPalette.muted)
            Text(item.goal)
                .font(.title2.bold())
                .foregroundStyle(AXPalette.ink)
                .textSelection(.enabled)
        }
    }

    private func bodyText(_ value: String) -> some View {
        Text(verbatim: value)
            .font(.body)
            .foregroundStyle(AXPalette.ink)
            .lineSpacing(5)
            .frame(maxWidth: .infinity, alignment: .leading)
            .textSelection(.enabled)
    }

    private func content(_ heading: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(heading)
                .font(.headline)
                .foregroundStyle(AXPalette.accent)
                .accessibilityAddTraits(.isHeader)
            bodyText(value)
        }
        .axPanel()
    }

    private func actions(_ captured: WorkItem) -> some View {
        let failed = captured.phase == "failed"
        let reviewing = captured.phase == "awaiting_plan"
        let title = failed ? "重新拟案" : (reviewing ? "批准执行" : "验收完成")
        let action = failed ? "retry" : (reviewing ? "approve" : "accept")
        let missingText = !failed && (reviewing ? captured.plan : captured.report).trimmed.isEmpty
        return HStack(spacing: 12) {
            if !failed {
                Button(reviewing ? "修改方案" : "再来一轮") { revising = captured }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
            }
            Button { submit(captured, action: action) } label: {
                Group {
                    if busy { ProgressView().tint(.white) } else { Text(title).bold() }
                }
                .frame(maxWidth: .infinity)
            }
            .axPrimaryAction()
            .disabled(missingText)
        }
        .disabled(!store.canWrite || busy)
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(AXPalette.surface.opacity(0.97))
    }

    private func submit(_ captured: WorkItem, action: String) {
        guard !busy else { return }
        busy = true
        Task {
            defer { busy = false }
            do {
                try await store.decide(captured, action: action, note: "")
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

private struct RevisionView: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let item: WorkItem
    @State private var note = ""
    @State private var busy = false
    @State private var error: String?
    @FocusState private var focused: Bool

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("希望下一轮如何修改？", text: $note, axis: .vertical)
                        .lineLimit(5...14)
                        .focused($focused)
                        .disabled(busy)
                } footer: {
                    HStack(alignment: .top) {
                        Text("负责人会重新提交方案供你审批。")
                        Spacer()
                        Text("\(note.count) / 2000")
                            .foregroundStyle(note.count > 2000 ? AXPalette.danger : AXPalette.muted)
                    }
                }
            }
            .axPage()
            .navigationTitle("修改意见")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }.disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("提交") {
                        busy = true
                        Task {
                            defer { busy = false }
                            do {
                                try await store.decide(item, action: "revise", note: note.trimmed)
                                dismiss()
                            } catch { self.error = error.localizedDescription }
                        }
                    }
                    .disabled(!store.canWrite || note.trimmed.isEmpty || note.count > 2000 || busy)
                }
            }
            .onAppear { focused = true }
            .axError($error)
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy)
    }
}
