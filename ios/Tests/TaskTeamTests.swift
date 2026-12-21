import Foundation
import XCTest
@testable import AgentX

final class TaskTeamTests: XCTestCase {
    private let item = WorkItem(id: "2a99b8ef-9a28-4da4-8bb4-11f528320b45", projectId: "p", goal: "",
                                phase: "executing", plan: "", report: "", revision: 8,
                                updatedAt: 30, createdAt: 5, round: 2)
    private var snapshot: Snapshot {
        Snapshot(deviceId: "pc", name: "PC", version: "2.1.1", protocolVersion: 1,
                 updatedAt: 30, harnesses: [], projects: [], tasks: [item], usage: [])
    }
    private var team: TaskTeam {
        let lead = AgentMember(role: "lead", number: 1, title: "", harness: "codex", model: "m",
                               effort: "high", state: "done", step: "draft", detail: "",
                               calls: 1, elapsedSeconds: 20, tokens: 155)
        let executor = AgentMember(role: "executor", number: 1, title: "执行", harness: "agy",
                                   model: "", effort: "", state: "working", step: "execute",
                                   detail: "", calls: 0, elapsedSeconds: 2, startedAt: 28,
                                   passedChecks: 1, totalChecks: 3, nickname: "海盐", nameCategory: "food")
        return TaskTeam(taskId: item.id, revision: item.revision, round: item.round,
                        phase: item.phase, members: [lead, executor])
    }

    func testGETOnlyForCanonicalTeamResource() {
        let path = "/v1/tasks/\(item.id)/team"
        XCTAssertTrue(RemoteRelay.permits(path, method: "GET"))
        for method in ["POST", "PUT", "DELETE", "HEAD", "get"] {
            XCTAssertFalse(RemoteRelay.permits(path, method: method))
        }
        for invalid in [
            path + "/", path + "?all=1", "/v1/tasks/\(item.id)/decision",
            "/v1/tasks/\(item.id.uppercased())/team", "/v1/tasks/../team",
            "/v1/tasks/2a99b8ef-9a28-1da4-8bb4-11f528320b45/team",
            "/v1/tasks/2a99b8ef-9a28-4da4-cbb4-11f528320b45/team"
        ] {
            XCTAssertFalse(RemoteRelay.permits(invalid, method: "GET"))
        }
    }

    func testDemandReadDoesNotNeedInlineMembersOrStaticActivity() async throws {
        let expected = team
        let reply = try JSONEncoder().encode(expected)
        var state = snapshot
        state.tasks[0].tokens = 200
        let result = try await TaskTeam.read(for: item, in: state, deviceID: "pc") { path in
            XCTAssertEqual(path, "/v1/tasks/\(expected.taskId)/team")
            return reply
        }
        XCTAssertEqual(result, expected)
        XCTAssertEqual(result.members.map(\.id), ["lead-1", "executor-1"])
        XCTAssertNil(result.members.first?.nickname)
        XCTAssertEqual(result.members.last?.nickname, "海盐")
        XCTAssertNil(result.members.last?.tokens)
    }

    func testOldServiceDoesNotReceiveUnsupportedRequest() async throws {
        var state = snapshot
        state.version = "2.1.0"
        do {
            _ = try await TaskTeam.read(for: item, in: state, deviceID: "pc") { _ in
                XCTFail("Legacy Windows relay silently drops an unknown endpoint")
                throw AgentError.offline
            }
            XCTFail("Unsupported version")
        } catch AgentError.message(let text) {
            XCTAssertTrue(text.contains("升级"))
        }
    }

    func testSelectionMustRemainOnSameDeviceProjectTaskAndRevision() {
        var current = snapshot
        XCTAssertThrowsError(try TaskTeam.validate(item, in: current, deviceID: "other"))
        current.tasks[0].projectId = "q"
        XCTAssertThrowsError(try TaskTeam.validate(item, in: current, deviceID: "pc"))
        current.tasks = [item]
        current.tasks[0].revision += 1
        XCTAssertThrowsError(try TaskTeam.validate(item, in: current, deviceID: "pc"))
        current.tasks = []
        XCTAssertThrowsError(try TaskTeam.validate(item, in: current, deviceID: "pc"))
    }

    func testRejectsDifferentTaskRevisionRoundOrPhase() async throws {
        var other = team, older = team, nextRound = team, advanced = team
        other.taskId = UUID().uuidString.lowercased()
        older.revision -= 1
        nextRound.round += 1
        advanced.phase = "awaiting_result"
        for invalid in [other, older, nextRound, advanced] {
            let reply = try JSONEncoder().encode(invalid)
            do {
                _ = try await TaskTeam.read(for: item, in: snapshot, deviceID: "pc") { _ in reply }
                XCTFail("Mismatched result accepted")
            } catch AgentError.stale {}
        }
    }

    func testRejectsDuplicateMemberIdentifiersAndInvalidProgress() async throws {
        var duplicate = team, invalidProgress = team
        duplicate.members.append(team.members[0])
        invalidProgress.members[1].passedChecks = 4
        for invalid in [duplicate, invalidProgress] {
            let reply = try JSONEncoder().encode(invalid)
            do {
                _ = try await TaskTeam.read(for: item, in: snapshot, deviceID: "pc") { _ in reply }
                XCTFail("Invalid team payload accepted")
            } catch AgentError.invalidResponse {}
        }
    }

    func testCanceledDetailReadDiscardsDeliveredBody() async throws {
        let state = snapshot, task = item
        let reply = try JSONEncoder().encode(team)
        let read = Task {
            try await TaskTeam.read(for: task, in: state, deviceID: "pc") { _ in
                withUnsafeCurrentTask { $0?.cancel() }
                return reply
            }
        }
        do {
            _ = try await read.value
            XCTFail("A canceled detail read must not update the view")
        } catch is CancellationError {}
    }
}
