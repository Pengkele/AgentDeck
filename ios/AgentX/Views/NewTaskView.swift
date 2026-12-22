import SwiftUI

struct NewTaskView: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var dictation = VoiceDictation()
    @StateObject private var shortcuts = VoiceShortcutController()
    @AppStorage(VoiceSources.storageKey) private var savedSources = Data()
    @State private var showingSettings = false
    @State private var goal = ""
    @State private var busy = false
    @State private var error: String?
    @State private var capture: Capture?
    @State private var captureTask: Task<Void, Never>?
    @FocusState private var focused: Bool
    let project: Project

    private struct Capture {
        let id = UUID()
        let shortcut: String?
        var isApple: Bool { shortcut == nil }
    }

    private var sources: VoiceSources { VoiceSources.load(savedSources) }
    private var visibleDraft: String {
        guard capture?.isApple == true else { return goal }
        return Self.appending(dictation.transcript, to: goal)
    }
    private var canSubmit: Bool {
        guard !busy, capture == nil, store.canWrite, !goal.trimmed.isEmpty else { return false }
        return goal.unicodeScalars.count <= 8000
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 15) {
                    Label(project.name, systemImage: "folder")
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(AXPalette.muted)
                    VStack(spacing: 12) {
                        TextField("希望这个项目实现什么？", text: Binding(
                            get: { visibleDraft },
                            set: { if capture == nil && !busy { goal = $0 } }
                        ), axis: .vertical)
                        .lineLimit(7...14)
                        .lineSpacing(5)
                        .focused($focused)
                        .foregroundStyle(AXPalette.ink)
                        .disabled(capture != nil || busy)
                        Divider()
                        if let capture {
                            recordingControls(capture)
                        } else {
                            inputControls
                        }
                    }
                    .axPanel()
                    HStack(alignment: .firstTextBaseline) {
                        Text("方案须经你批准后才会执行。")
                        Spacer(minLength: 4)
                        let count = visibleDraft.unicodeScalars.count
                        Text("\(count) / 8000")
                            .monospacedDigit()
                            .foregroundStyle(count > 8000 ? AXPalette.danger : AXPalette.muted)
                    }
                    .font(.footnote)
                    .foregroundStyle(AXPalette.muted)
                    if let policy = project.config?.gitDelivery {
                        Label("Git · " + GitPolicy.title(policy.mode), systemImage: "arrow.triangle.branch")
                            .font(.footnote).foregroundStyle(AXPalette.accent)
                    }
                    Button {
                        focused = false
                        showingSettings = true
                    } label: {
                        HStack(spacing: 10) {
                            Label("语音来源", systemImage: "waveform")
                                .foregroundStyle(AXPalette.ink)
                                .layoutPriority(1)
                            Spacer(minLength: 0)
                            Text(sources.preferred.map { "快捷指令 · " + $0 } ?? "Apple 听写")
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Image(systemName: "chevron.right").font(.caption.bold())
                        }
                        .font(.subheadline.weight(.medium))
                        .axPanel()
                    }
                    .disabled(capture != nil || busy)
                    if !store.canWrite { ConnectionNote() }
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .axPage()
            .navigationTitle("发起任务")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") {
                        cancelCapture()
                        dismiss()
                    }
                    .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if busy { ProgressView() }
                    else { Button("拟定方案", action: submit).disabled(!canSubmit) }
                }
            }
            .sheet(isPresented: $showingSettings) {
                VoiceSettingsView(savedSources: $savedSources)
            }
            .axError($error)
        }
        .interactiveDismissDisabled(busy)
        .onChange(of: dictation.isRecording) { _, recording in
            if !recording { finishApple() }
        }
        .onChange(of: scenePhase) { _, phase in
            // A shortcut must be allowed to open another app and return.
            guard phase == .background, capture?.isApple == true else { return }
            if dictation.isStarting { cancelCapture() } else { finishApple() }
        }
        .onDisappear(perform: cancelCapture)
    }

    private var inputControls: some View {
        HStack(spacing: 9) {
            Button(action: beginCapture) {
                Label("语音输入", systemImage: "mic.fill")
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 15)
                    .frame(minHeight: 44)
                    .foregroundStyle(.white)
                    .background(AXPalette.blue, in: Capsule())
            }
            .buttonStyle(.plain)
            Spacer(minLength: 1)
            Button {
                focused.toggle()
            } label: {
                Image(systemName: focused ? "keyboard.chevron.compact.down" : "keyboard")
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel(focused ? "收起键盘" : "键盘输入")
            PasteButton(payloadType: String.self) { values in
                guard !busy, capture == nil else { return }
                goal = Self.appending(values.joined(separator: "\n"), to: goal)
            }
            .labelStyle(.iconOnly)
            .buttonBorderShape(.circle)
            .tint(AXPalette.blue)
            .accessibilityLabel("粘贴文字")
        }
        .disabled(busy)
    }

    private func recordingControls(_ active: Capture) -> some View {
        HStack(spacing: 10) {
            if active.isApple && dictation.isRecording {
                Button(action: finishApple) {
                    Label("结束听写", systemImage: "stop.circle.fill")
                        .foregroundStyle(AXPalette.danger)
                }
                Spacer()
                Button("放弃", action: cancelCapture)
            } else {
                ProgressView()
                Text(active.isApple ? "正在准备听写" : "等待快捷指令返回")
                    .foregroundStyle(AXPalette.muted)
                Spacer()
                Button("取消", action: cancelCapture)
            }
        }
        .font(.subheadline.weight(.medium))
        .frame(minHeight: 44)
    }

    /// Keep typed content intact, including newlines. The draft is never an input to a shortcut.
    nonisolated static func appending(_ text: String, to draft: String) -> String {
        guard !text.trimmed.isEmpty else { return draft }
        if draft.isEmpty || draft.last?.isWhitespace == true { return draft + text }
        return draft + "\n" + text
    }

    private func beginCapture() {
        guard !busy, capture == nil else { return }
        focused = false
        let request = Capture(shortcut: sources.preferred)
        capture = request
        captureTask = Task { @MainActor in
            guard capture?.id == request.id, !Task.isCancelled else { return }
            do {
                if let name = request.shortcut {
                    let text = try await shortcuts.run(name: name)
                    guard capture?.id == request.id, !Task.isCancelled else { return }
                    goal = Self.appending(text, to: goal)
                    capture = nil
                    captureTask = nil
                } else {
                    try await dictation.start()
                    guard capture?.id == request.id, !Task.isCancelled else { return }
                    if !dictation.isRecording { finishApple() }
                }
            } catch {
                guard capture?.id == request.id else { return }
                capture = nil
                captureTask = nil
                if !(error is CancellationError) { self.error = error.localizedDescription }
            }
        }
    }

    private func finishApple() {
        guard capture?.isApple == true else { return }
        capture = nil
        captureTask = nil
        dictation.stop()
        goal = Self.appending(dictation.transcript, to: goal)
        error = dictation.error
        dictation.cancel()
    }

    private func cancelCapture() {
        capture = nil
        captureTask?.cancel()
        captureTask = nil
        shortcuts.cancel()
        dictation.cancel()
    }

    private func submit() {
        guard canSubmit else { return }
        let approvedDraft = goal.trimmed
        let deviceID = store.selectedID
        busy = true
        Task {
            defer { busy = false }
            guard deviceID == store.selectedID else { return }
            do {
                try await store.create(goal: approvedDraft, projectID: project.id)
                dismiss()
            } catch { self.error = error.localizedDescription }
        }
    }
}
