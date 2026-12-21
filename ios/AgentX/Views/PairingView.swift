import AVFoundation
import PhotosUI
import SwiftUI
import Vision
import VisionKit

struct WelcomeView: View {
    @EnvironmentObject private var store: AgentStore
    let connect: () -> Void

    var body: some View {
        ScrollView {
            VStack(spacing: 24) {
                VStack(spacing: 14) {
                    Image("Brand")
                        .resizable()
                        .frame(width: 90, height: 90)
                        .clipShape(RoundedRectangle(cornerRadius: 21, style: .continuous))
                        .accessibilityHidden(true)
                    Text("AgentX")
                        .font(.system(.largeTitle, design: .rounded, weight: .bold))
                    Text("在 iPhone 上审批方案、验收成果")
                        .font(.subheadline)
                        .multilineTextAlignment(.center)
                }
                .foregroundStyle(.white)
                .padding(.vertical, 68)
                .frame(maxWidth: .infinity)
                .background(MagneticField())
                .clipShape(RoundedRectangle(cornerRadius: 30, style: .continuous))

                Text(store.lastError ?? "在电脑上启动 AgentX 服务，扫描配对码，项目会自动同步到手机。")
                    .font(.body)
                    .foregroundStyle(AXPalette.muted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 15)

                Button(action: connect) {
                    Label("连接电脑", systemImage: "qrcode.viewfinder")
                        .frame(maxWidth: .infinity)
                }
                .axPrimaryAction()
            }
            .padding(22)
            .padding(.top, 28)
        }
        .axPage()
    }
}

struct PairingView: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let recovering: Bool
    @State private var scanning = false
    @State private var cameraChecked = false
    @State private var busy = false
    @State private var error: String?
    @State private var photo: PhotosPickerItem?
    @State private var code = ""
    @State private var manual = false

    init(recovering: Bool = false) { self.recovering = recovering }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 22) {
                    if busy {
                        ProgressView(recovering ? "正在恢复外网" : "正在连接")
                            .frame(maxWidth: .infinity, minHeight: 240)
                    } else if !cameraChecked && !manual {
                        ProgressView().frame(maxWidth: .infinity, minHeight: 240)
                    } else if scanning && !manual && error == nil {
                        QRScanner(recovering: recovering, onCode: submit, onUnavailable: { scanning = false })
                            .aspectRatio(1, contentMode: .fit)
                            .frame(maxWidth: 390)
                            .clipShape(RoundedRectangle(cornerRadius: 26))
                            .accessibilityLabel(recovering ? "扫描电脑上的外网恢复码" : "扫描电脑上的二维码")
                    } else if !manual {
                        Image(systemName: "qrcode.viewfinder")
                            .font(.system(size: 90, weight: .light))
                            .foregroundStyle(AXPalette.accent)
                            .frame(maxWidth: .infinity, minHeight: 170)
                            .accessibilityHidden(true)
                        Text("相机不可用时，可从照片中选取二维码。")
                            .font(.subheadline)
                            .foregroundStyle(AXPalette.muted)
                    }
                    if !busy {
                        PhotosPicker(selection: $photo, matching: .images) {
                            Label("从照片选取", systemImage: "photo")
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.large)

                        DisclosureGroup(recovering ? "粘贴外网恢复码" : "粘贴配对或恢复信息", isExpanded: $manual) {
                            SecureField("完整内容", text: $code)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                                .textFieldStyle(.roundedBorder)
                                .padding(.vertical, 10)
                            Button(recovering ? "恢复外网" : "连接") { submit(code.trimmed) }
                                .axPrimaryAction()
                                .disabled(code.trimmed.isEmpty)
                        }
                        .axPanel()
                        Text(recovering ? "请扫描自己电脑上的外网恢复码。" : "只扫描自己电脑上的二维码。")
                            .font(.footnote)
                            .foregroundStyle(AXPalette.muted)
                    }
                }
                .padding(22)
            }
            .axPage()
            .navigationTitle(recovering ? "扫码恢复外网" : "连接电脑")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }.disabled(busy)
                }
            }
            .task {
                defer { cameraChecked = true }
                guard DataScannerViewController.isSupported else { return }
                let allowed = await AVCaptureDevice.requestAccess(for: .video)
                scanning = allowed && DataScannerViewController.isAvailable
            }
            .onChange(of: photo) { _, item in
                guard let item, !busy else { return }
                busy = true
                Task {
                    defer { photo = nil }
                    do {
                        guard let data = try await item.loadTransferable(type: Data.self),
                              let text = try await Self.decodeQR(data, recovering: recovering) else {
                            busy = false
                            error = recovering ? "未识别到外网恢复码。" : "未识别到二维码，请选择清晰完整的照片。"
                            return
                        }
                        await connect(text)
                    } catch {
                        busy = false
                        self.error = "读取照片失败，请重新选取。"
                    }
                }
            }
            .axError($error)
        }
        .interactiveDismissDisabled(busy)
    }

    private func submit(_ text: String) {
        guard !busy, error == nil else { return }
        busy = true
        Task { await connect(text) }
    }

    private func connect(_ text: String) async {
        defer { busy = false }
        if recovering && !text.hasPrefix("agentx-roam:1:") {
            error = "请使用电脑上的外网恢复码。"
            return
        }
        do {
            try await store.pair(text)
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private nonisolated static func decodeQR(_ data: Data, recovering: Bool) async throws -> String? {
        let request = VNDetectBarcodesRequest()
        request.symbologies = [.qr]
        try VNImageRequestHandler(data: data, options: [:]).perform([request])
        let values = (request.results ?? []).compactMap(\.payloadStringValue)
        return values.first { !recovering || $0.hasPrefix("agentx-roam:1:") }
    }
}

private struct QRScanner: UIViewControllerRepresentable {
    let recovering: Bool
    let onCode: (String) -> Void
    let onUnavailable: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let view = DataScannerViewController(
            recognizedDataTypes: [.barcode(symbologies: [.qr])],
            qualityLevel: .balanced,
            recognizesMultipleItems: recovering,
            isGuidanceEnabled: true,
            isHighlightingEnabled: true
        )
        view.delegate = context.coordinator
        DispatchQueue.main.async { [weak view] in
            guard let view, view.delegate != nil else { return }
            do { try view.startScanning() } catch { onUnavailable() }
        }
        return view
    }

    func updateUIViewController(_ view: DataScannerViewController, context: Context) {}

    static func dismantleUIViewController(_ view: DataScannerViewController, coordinator: Coordinator) {
        view.delegate = nil
        view.stopScanning()
    }

    @MainActor final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        let scanner: QRScanner

        init(_ scanner: QRScanner) { self.scanner = scanner }

        func dataScanner(
            _ dataScanner: DataScannerViewController,
            didAdd addedItems: [RecognizedItem],
            allItems: [RecognizedItem]
        ) {
            for case .barcode(let item) in addedItems {
                guard let text = item.payloadStringValue else { continue }
                if scanner.recovering && !text.hasPrefix("agentx-roam:1:") { continue }
                dataScanner.stopScanning()
                scanner.onCode(text)
                break
            }
        }

        func dataScanner(
            _ dataScanner: DataScannerViewController,
            becameUnavailableWithError error: DataScannerViewController.ScanningUnavailable
        ) {
            scanner.onUnavailable()
        }
    }
}
