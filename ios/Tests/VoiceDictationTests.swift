import XCTest
@testable import AgentX

private final class FakeCapture: DictationCapture {
    var callback: (@MainActor (String?, Bool, Bool) -> Void)?
    var starts = 0
    var releases = 0
    var fail = false

    func begin(_ update: @escaping @MainActor (String?, Bool, Bool) -> Void) throws {
        starts += 1
        callback = update
        if fail { throw AgentError.offline }
    }

    func end() { releases += 1 }
}

final class VoiceDictationTests: XCTestCase {
    @MainActor func testDraftUpdatesStopAndStaleCallback() async throws {
        let capture = FakeCapture()
        var authorizations = 0
        let dictation = VoiceDictation(authorize: { authorizations += 1 }, makeCapture: { capture })
        XCTAssertEqual(authorizations, 0)
        XCTAssertFalse(dictation.isRecording)
        try await dictation.start()
        try await dictation.start()
        XCTAssertTrue(dictation.isRecording)
        XCTAssertEqual(capture.starts, 1)
        XCTAssertEqual(authorizations, 1)
        let previous = try XCTUnwrap(capture.callback)
        previous("修改首页", false, false)
        previous("修改首页布局", false, false)
        XCTAssertEqual(dictation.transcript, "修改首页布局")
        dictation.stop()
        XCTAssertFalse(dictation.isRecording)
        XCTAssertEqual(capture.releases, 1)
        XCTAssertEqual(dictation.transcript, "修改首页布局")
        try await dictation.start()
        previous("旧会话", true, false)
        XCTAssertTrue(dictation.isRecording)
        XCTAssertEqual(dictation.transcript, "")
        capture.callback?("任务草稿", true, false)
        XCTAssertFalse(dictation.isRecording)
        XCTAssertEqual(dictation.transcript, "任务草稿")
        XCTAssertEqual(capture.releases, 2)
        dictation.cancel()
        XCTAssertEqual(dictation.transcript, "")
        XCTAssertEqual(capture.releases, 2)
    }

    @MainActor func testErrorsAndCancellationReleaseCapture() async throws {
        let capture = FakeCapture()
        let dictation = VoiceDictation(authorize: {}, makeCapture: { capture })
        capture.fail = true
        do {
            try await dictation.start()
            XCTFail("Failed microphone startup must be reported")
        } catch {
            XCTAssertNotNil(dictation.error)
            XCTAssertFalse(dictation.isStarting)
            XCTAssertFalse(dictation.isRecording)
            XCTAssertEqual(capture.releases, 1)
        }
        capture.fail = false
        try await dictation.start()
        capture.callback?("保留草稿", false, true)
        XCTAssertEqual(dictation.transcript, "保留草稿")
        XCTAssertNotNil(dictation.error)
        XCTAssertFalse(dictation.isRecording)
        try await dictation.start()
        capture.callback?("丢弃草稿", false, false)
        dictation.cancel()
        capture.callback?("已经取消", true, false)
        XCTAssertEqual(dictation.transcript, "")
        XCTAssertNil(dictation.error)
        XCTAssertEqual(capture.releases, 3)
    }

    @MainActor func testPermissionFailureDoesNotActivateMicrophone() async {
        let capture = FakeCapture()
        let dictation = VoiceDictation(authorize: { throw AgentError.credentials }, makeCapture: { capture })
        do {
            try await dictation.start()
            XCTFail("Permission failure must be reported")
        } catch {
            XCTAssertFalse(dictation.isStarting)
            XCTAssertFalse(dictation.isRecording)
            XCTAssertEqual(capture.starts, 0)
        }
    }
}
