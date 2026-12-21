import Foundation
import XCTest
@testable import AgentX

final class VoiceShortcutTests: XCTestCase {
    private static func callback(_ launch: URL, _ field: String, _ suffix: String = "") -> URL? {
        let parts = URLComponents(url: launch, resolvingAgainstBaseURL: false)
        guard let target = parts?.queryItems?.first(where: { $0.name == field })?.value else { return nil }
        return URL(string: target + suffix)
    }

    func testManifestPreservesWidgetLinksAndDeclaresVoicePrivacy() throws {
        let info = try XCTUnwrap(Bundle.main.infoDictionary)
        let types = try XCTUnwrap(info["CFBundleURLTypes"] as? [[String: Any]])
        let schemes = types.flatMap { $0["CFBundleURLSchemes"] as? [String] ?? [] }
        XCTAssertTrue(schemes.contains("agentx"))
        XCTAssertTrue(schemes.contains("agentx-voice"))
        XCTAssertFalse((info["NSMicrophoneUsageDescription"] as? String ?? "").isEmpty)
        XCTAssertTrue((info["NSSpeechRecognitionUsageDescription"] as? String ?? "").contains("Apple"))
    }

    func testExactNameAndOnlyCallbacksAreSent() throws {
        let name = "  AI + 语音 ☕️ &x-success=wrong#? / %20 "
        let call = try VoiceShortcutCall(name: name)
        let url = try XCTUnwrap(URLComponents(url: call.launchURL, resolvingAgainstBaseURL: false))
        XCTAssertEqual(url.scheme, "shortcuts")
        XCTAssertEqual(url.host, "x-callback-url")
        XCTAssertEqual(url.path, "/run-shortcut")
        let params = try XCTUnwrap(url.queryItems)
        XCTAssertEqual(params.map(\.name), ["name", "x-success", "x-cancel", "x-error"])
        XCTAssertEqual(params.first?.value, name)
        XCTAssertTrue(url.percentEncodedQuery?.contains("%2B") == true)
        XCTAssertNotEqual(try VoiceShortcutCall(name: name).nonce, call.nonce)
        for invalid in ["", "   ", "X\nY", "X\u{0}Y"] {
            XCTAssertThrowsError(try VoiceShortcutCall(name: invalid))
        }
    }

    func testRejectsWrongSourceExpiredOrAmbiguousOutput() throws {
        let call = try VoiceShortcutCall(name: "听写")
        let ok = try XCTUnwrap(Self.callback(call.launchURL, "x-success"))
        let other = try VoiceShortcutCall(name: "听写")
        let valid = try XCTUnwrap(Self.callback(call.launchURL, "x-success", "?result=A%2BB%26C%0A2"))
        XCTAssertNil(other.response(valid))
        XCTAssertEqual(try call.response(valid)?.get(), "A+B&C\n2")
        XCTAssertThrowsError(try call.response(valid, now: call.expires)?.get()) { error in
            XCTAssertEqual(error as? VoiceShortcutError, .expired)
        }
        for raw in [
            ok.absoluteString + "?result=first&result=second",
            ok.absoluteString + "?result=text&submit=1",
            ok.absoluteString + "?submit=1",
            ok.absoluteString + "/next?result=wrong",
            ok.absoluteString + "?result=text#fragment",
            valid.absoluteString.replacingOccurrences(of: "agentx-voice://", with: "agentx://"),
            valid.absoluteString.replacingOccurrences(of: "shortcuts/", with: "shortcuts.test/"),
            valid.absoluteString.replacingOccurrences(of: "shortcuts/", with: "user@shortcuts/"),
            valid.absoluteString.replacingOccurrences(of: "shortcuts/", with: "shortcuts:99/")
        ] {
            XCTAssertNil(call.response(try XCTUnwrap(URL(string: raw))))
        }
        let empty = try XCTUnwrap(Self.callback(call.launchURL, "x-success", "?result=%20"))
        XCTAssertThrowsError(try call.response(empty)?.get())
        let huge = try XCTUnwrap(Self.callback(call.launchURL, "x-success",
                                               "?result=" + String(repeating: "a", count: 8_001)))
        XCTAssertThrowsError(try call.response(huge)?.get()) { error in
            XCTAssertEqual(error as? VoiceShortcutError, .tooLong)
        }
        let error = try XCTUnwrap(Self.callback(call.launchURL, "x-error", "?errorMessage=Private"))
        XCTAssertThrowsError(try call.response(error)?.get()) { failure in
            XCTAssertEqual(failure as? VoiceShortcutError, .failed)
            XCTAssertFalse(failure.localizedDescription.contains("Private"))
        }
    }

    @MainActor
    func testOneLiveCallConsumesOneResultAndPreservesDraft() async throws {
        let foreign = try VoiceShortcutCall(name: "另一个")
        let unrelated = try XCTUnwrap(Self.callback(foreign.launchURL, "x-success", "?result=other"))
        XCTAssertFalse(VoiceShortcutController.handle(unrelated))
        let controller = VoiceShortcutController { launch in
            guard let callback = Self.callback(launch, "x-success", "?result=next") else { return false }
            XCTAssertFalse(VoiceShortcutController.handle(unrelated))
            XCTAssertTrue(VoiceShortcutController.handle(callback))
            XCTAssertFalse(VoiceShortcutController.handle(callback))
            return false // Late completion of open must not overwrite a received result.
        }
        let text = try await controller.run(name: "语音")
        XCTAssertFalse(controller.isRunning)
        XCTAssertEqual(NewTaskView.appending(text, to: "original"), "original\nnext")
        XCTAssertEqual(NewTaskView.appending(text, to: "line\n"), "line\nnext")
        XCTAssertEqual(NewTaskView.appending("  ", to: "original"), "original")
    }

    @MainActor
    func testCancellationAndUnavailableAppReleasePendingCall() async throws {
        let controller = VoiceShortcutController { launch in
            guard let cancel = Self.callback(launch, "x-cancel"),
                  let late = Self.callback(launch, "x-success", "?result=late") else { return false }
            XCTAssertTrue(VoiceShortcutController.handle(cancel))
            XCTAssertFalse(VoiceShortcutController.handle(late))
            return false
        }
        do {
            _ = try await controller.run(name: "取消")
            XCTFail("Cancelled callback returned text")
        } catch is CancellationError {}
        let missing = VoiceShortcutController { _ in false }
        do {
            _ = try await missing.run(name: "missing")
            XCTFail("Missing Shortcuts app returned text")
        } catch VoiceShortcutError.unavailable {}
        XCTAssertFalse(missing.isRunning)
    }

    func testSavedSourcesRetainOnlyNamesAndChoice() throws {
        var sources = VoiceSources()
        sources.save("AI 语音", replacing: nil, makeDefault: true)
        sources.save("备选", replacing: nil, makeDefault: false)
        sources.save("备选", replacing: nil, makeDefault: false)
        XCTAssertEqual(sources.names, ["AI 语音", "备选"])
        XCTAssertEqual(sources.preferred, "AI 语音")
        let data = try JSONEncoder().encode(sources)
        XCTAssertEqual(VoiceSources.load(data), sources)
        sources.save("AI 2", replacing: "AI 语音", makeDefault: true)
        XCTAssertEqual(sources.preferred, "AI 2")
        sources.select(nil)
        XCTAssertNil(sources.preferred)
        sources.select("备选")
        sources.remove("备选")
        XCTAssertNil(sources.preferred)
        XCTAssertEqual(sources.names, ["AI 2"])
        XCTAssertEqual(VoiceSources.load(Data("invalid".utf8)), VoiceSources())
    }
}
