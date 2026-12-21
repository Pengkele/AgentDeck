import AVFoundation
import Combine
import Speech
import UIKit

/// The editor decides what to do with a transcript. No app or network client
/// is referenced here, so even a final result is only editable draft text.
@MainActor
final class VoiceDictation: ObservableObject {
    @Published private(set) var isStarting = false
    @Published private(set) var isRecording = false
    @Published private(set) var transcript = ""
    @Published private(set) var error: String?

    private let authorize: () async throws -> Void
    private let makeCapture: () -> DictationCapture
    private var permission: Task<Void, Error>?
    private var capture: DictationCapture?
    private var current: UUID?
    private var observers = Set<AnyCancellable>()

    convenience init() {
        self.init(authorize: MicrophoneCapture.authorize, makeCapture: { MicrophoneCapture() })
    }

    init(authorize: @escaping () async throws -> Void, makeCapture: @escaping () -> DictationCapture) {
        self.authorize = authorize
        self.makeCapture = makeCapture
        let center = NotificationCenter.default
        center.publisher(for: UIApplication.didEnterBackgroundNotification)
            .merge(with: center.publisher(for: AVAudioSession.interruptionNotification))
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.stop() }
            .store(in: &observers)
        // Permission sheets may temporarily make the app inactive. Only
        // interrupt an existing recording in that case.
        center.publisher(for: UIApplication.willResignActiveNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in
                if self?.isRecording == true { self?.stop() }
            }
            .store(in: &observers)
    }

    func start() async throws {
        guard current == nil else { return }
        let id = UUID()
        current = id
        isStarting = true
        transcript = ""
        error = nil
        do {
            try Task.checkCancellation()
            let prompt = Task { [authorize] in try await authorize() }
            permission = prompt
            try await withTaskCancellationHandler {
                try await prompt.value
            } onCancel: {
                prompt.cancel()
            }
            try Task.checkCancellation()
            guard current == id else { return }
            permission = nil
            let capture = makeCapture()
            self.capture = capture
            try capture.begin { [weak self] text, final, failed in
                guard let self, current == id else { return }
                if let text, !text.isEmpty { transcript = text }
                if failed && !final {
                    error = "听写中断，请重试或使用键盘输入。"
                }
                if final || failed { stop() }
            }
            isStarting = false
            isRecording = current == id
        } catch let cause {
            guard current == id else { return }
            stop()
            if cause is CancellationError { throw cause }
            let failure = cause as? DictationFailure ?? .audio
            error = failure.localizedDescription
            throw failure
        }
    }

    func stop() {
        current = nil
        permission?.cancel()
        permission = nil
        capture?.end()
        capture = nil
        isStarting = false
        isRecording = false
    }

    func cancel() {
        stop()
        transcript = ""
        error = nil
    }
}

protocol DictationCapture: AnyObject {
    func begin(_ update: @escaping @MainActor (String?, Bool, Bool) -> Void) throws
    func end()
}

private enum DictationFailure: LocalizedError {
    case microphone, recognition, language, audio
    var errorDescription: String? {
        switch self {
        case .microphone: return "请在设置中允许 AgentX 使用麦克风。"
        case .recognition: return "请在设置中允许 AgentX 使用语音识别。"
        case .language: return "中文听写暂不可用，请检查网络或使用键盘输入。"
        case .audio: return "无法启动麦克风，请稍后重试。"
        }
    }
}

// Audio taps and recognition callbacks run on framework-owned queues. Only
// strings and flags cross back to the main actor.
private final class MicrophoneCapture: DictationCapture {
    private let engine = AVAudioEngine()
    private let request = SFSpeechAudioBufferRecognitionRequest()
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "zh-CN"))
    private var task: SFSpeechRecognitionTask?
    private var tapInstalled = false
    private var activated = false

    static func authorize() async throws {
        guard await AVAudioApplication.requestRecordPermission() else {
            throw DictationFailure.microphone
        }
        try Task.checkCancellation()
        let status: SFSpeechRecognizerAuthorizationStatus = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0) }
        }
        guard status == .authorized else { throw DictationFailure.recognition }
    }

    func begin(_ update: @escaping @MainActor (String?, Bool, Bool) -> Void) throws {
        guard let recognizer, recognizer.supportsOnDeviceRecognition || recognizer.isAvailable
        else { throw DictationFailure.language }
        request.requiresOnDeviceRecognition = recognizer.supportsOnDeviceRecognition
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        request.addsPunctuation = true
        request.contextualStrings = ["AgentX", "MAGIX", "Codex", "Claude Code", "Antigravity"]

        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.record, mode: .measurement)
        try session.setActive(true)
        activated = true
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw DictationFailure.audio }
        input.installTap(onBus: 0, bufferSize: 1_024, format: format) { [request] buffer, _ in
            request.append(buffer)
        }
        tapInstalled = true
        task = recognizer.recognitionTask(with: request) { result, error in
            let text = result?.bestTranscription.formattedString
            let final = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in update(text, final, failed) }
        }
        engine.prepare()
        try engine.start()
    }

    func end() {
        if engine.isRunning { engine.stop() }
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
            request.endAudio()
        }
        task?.cancel()
        task = nil
        if activated {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            activated = false
        }
    }

    deinit { end() }
}
