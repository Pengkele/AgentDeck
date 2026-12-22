import SwiftUI
import AVFoundation

struct DecisionBrief: Codable, Hashable, Sendable {
    let stage: String
    let headline: String
    let tradeoff: String
    let risk: String
    let passes: Int
}

extension WorkItem {
    // Decisions, delivery and pass/fail always come from the host state.
    var currentBrief: DecisionBrief? {
        guard let brief, !brief.headline.trimmed.isEmpty else { return nil }
        switch phase {
        case "awaiting_plan": return brief.stage == "plan" ? brief : nil
        case "awaiting_result", "completed", "merging", "delivering", "delivery_failed":
            return brief.stage == "result" ? brief : nil
        default: return nil
        }
    }

    var decisionPrompt: String? {
        guard currentBrief != nil else { return nil }
        switch decisionAction {
        case "approveGit":
            return delivery?.mode == "commit" ? "是否批准执行并在本机提交？" : "是否批准执行并在检查通过后推送？"
        case "approve": return "是否批准按方案执行？"
        case "mergeGit": return "是否验收并合并到 dev？"
        case "accept", "acceptGit": return "是否验收本次成果？"
        default: return nil
        }
    }
}

@MainActor
private final class BriefReader: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    private let voice = AVSpeechSynthesizer()
    @Published private(set) var playing = false
    private var current: ObjectIdentifier?

    func toggle(_ lines: [String]) {
        if playing { stop(); return }
        let utterance = AVSpeechUtterance(string: lines.joined(separator: "\n"))
        utterance.voice = AVSpeechSynthesisVoice(language: "zh-CN")
        voice.delegate = self
        current = ObjectIdentifier(utterance)
        playing = true
        voice.speak(utterance)
    }

    func stop() {
        current = nil
        playing = false
        voice.stopSpeaking(at: .immediate)
    }

    private nonisolated func ended(_ utterance: AVSpeechUtterance) {
        let key = ObjectIdentifier(utterance)
        Task { @MainActor [weak self] in
            guard self?.current == key else { return }
            self?.playing = false
            self?.current = nil
        }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                      didFinish utterance: AVSpeechUtterance) { ended(utterance) }
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                      didCancel utterance: AVSpeechUtterance) { ended(utterance) }
}

struct BriefPanel: View {
    let brief: DecisionBrief
    let prompt: String?
    @StateObject private var reader = BriefReader()
    @Environment(\.scenePhase) private var scene

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("翻译员简报", systemImage: "text.bubble.fill")
                    .font(.subheadline.bold()).foregroundStyle(AXPalette.accent)
                Spacer()
                Button {
                    reader.toggle([brief.headline, brief.tradeoff, brief.risk, prompt].compactMap { $0 })
                } label: {
                    Label(reader.playing ? "停止" : "朗读",
                          systemImage: reader.playing ? "stop.fill" : "speaker.wave.2.fill")
                        .font(.subheadline.weight(.medium))
                }
                .buttonStyle(.bordered)
            }
            Text(verbatim: brief.headline).font(.headline).foregroundStyle(AXPalette.ink)
            ForEach([brief.tradeoff, brief.risk].indices, id: \.self) { index in
                let text = index == 0 ? brief.tradeoff : brief.risk
                if !text.isEmpty {
                    Text(verbatim: text).font(.subheadline).foregroundStyle(AXPalette.muted)
                }
            }
            if let prompt {
                Divider()
                Text(verbatim: prompt).font(.subheadline.bold()).foregroundStyle(AXPalette.ink)
            }
            if brief.passes > 1 {
                Text("团队已完成 \(brief.passes) 次\(brief.stage == "plan" ? "内审" : "复核")")
                    .font(.caption).foregroundStyle(AXPalette.muted)
            }
        }
        .lineSpacing(3)
        .frame(maxWidth: .infinity, alignment: .leading)
        .axPanel()
        .onDisappear { reader.stop() }
        .onChange(of: scene) { _, phase in if phase != .active { reader.stop() } }
    }
}
