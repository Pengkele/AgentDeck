import XCTest
@testable import AgentX

final class WidgetLayoutTests: XCTestCase {
    func testOriginalSnapshotStillDecodes() throws {
        let json = """
        {"updatedAt":100,"deviceName":"Studio","decisions":1,"running":0,
        "usage":[{"id":"1","name":"Codex","remaining":0.25,"detail":"5 h"}]}
        """
        let original = try JSONDecoder().decode(WidgetSnapshot.self, from: Data(json.utf8))
        XCTAssertNil(original.activity)
        XCTAssertNil(original.usage.first?.cost)
        XCTAssertNil(original.usage.first?.tokens)
        XCTAssertEqual(original.usage.first?.remaining, 0.25)
    }
}

#if DEBUG && targetEnvironment(simulator)
import SwiftUI
import WidgetKit

extension WidgetLayoutTests {
    func testUsageWindowsAreNotAddedTogether() {
        let state = WidgetSnapshot(
            updatedAt: Date(), deviceName: "Office", decisions: 1, running: 2,
            usage: [
                WidgetUsage(id: "a", name: "Codex", detail: "每日", remaining: 0.5, tokens: 100),
                WidgetUsage(id: "b", name: "Codex", detail: "每周", remaining: 0.1, tokens: 200),
                WidgetUsage(id: "c", name: "Claude", detail: "最近请求", remaining: nil, tokens: 30)
            ]
        )
        XCTAssertEqual(state.busiestWindow?.id, "b")
        XCTAssertEqual(state.rows.map(\.id), ["b", "c", "a"])
        XCTAssertEqual(state.tokenReading, "Codex 100 tokens")
    }

    @MainActor func testRenderGalleryForReview() async {
        for scheme in [ColorScheme.light, .dark] {
            let content = WidgetReview(scheme: scheme)
                .environment(\.locale, Locale(identifier: "zh_CN"))
                .environment(\.colorScheme, scheme)
            let renderer = ImageRenderer(content: content)
            renderer.scale = 3
            let name = scheme == .light ? "light-widgets.png" : "dark-widgets.png"
            if let image = renderer.uiImage?.pngData() {
                let target = URL.documentsDirectory.appending(path: name)
                try? image.write(to: target, options: .atomic)
            }
        }
    }
}

/// A layout review sheet, not an imitation of the system's lock screen.
private struct WidgetReview: View {
    let scheme: ColorScheme
    private let data = WidgetSnapshot.widgetGallerySample

    var body: some View {
        VStack(spacing: 16) {
            HStack(spacing: 14) {
                panel(.systemSmall, width: 158, height: 158)
                VStack(spacing: 10) {
                    panel(.accessoryRectangular, width: 166, height: 74, focus: .tasks)
                    panel(.accessoryRectangular, width: 166, height: 74, focus: .usage)
                }
            }
            panel(.systemMedium, width: 338, height: 158)
            panel(.systemLarge, width: 338, height: 354)
            HStack(spacing: 10) {
                panel(.accessoryCircular, width: 70, height: 70, focus: .tasks)
                panel(.accessoryCircular, width: 70, height: 70, focus: .usage)
                VStack(spacing: 8) {
                    panel(.accessoryInline, width: 178, height: 30, focus: .tasks)
                    panel(.accessoryInline, width: 178, height: 30, focus: .usage)
                }
            }
        }
        .padding(18)
        .background(scheme == .dark ? Color.black : Color(white: 0.90))
    }

    private func panel(
        _ family: WidgetFamily, width: CGFloat, height: CGFloat, focus: WidgetFocus = .overview
    ) -> some View {
        WidgetLayout(family: family, focus: focus, snapshot: data, now: data.updatedAt)
            .padding(focus == .overview ? 14 : 6)
            .frame(width: width, height: height)
            .background(WidgetBackdrop())
            .clipShape(RoundedRectangle(cornerRadius: family == .accessoryCircular ? 35 : 19))
    }
}
#endif
