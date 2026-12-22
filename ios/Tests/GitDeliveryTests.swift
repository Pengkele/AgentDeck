import Foundation
import XCTest
@testable import AgentX

final class GitDeliveryTests: XCTestCase {
    let sha = String(repeating: "a", count: 40)
    let base = String(repeating: "b", count: 40)

    func testExplicitOptOutAndOldHosts() throws {
        let seat = RoleBinding(harness: "codex", model: "", effort: "")
        var team = Config(lead: seat, supervisors: [seat], executors: [seat], scout: seat,
                          minutes: 60, schedule: Schedule(unit: "off", every: 1))
        let legacy = try JSONSerialization.jsonObject(with: team.encoded(for: 2)) as? [String: Any]
        XCTAssertNil(legacy?["gitDelivery"])
        let explicit = try JSONSerialization.jsonObject(with: team.encoded(for: 2, gitVersion: 1)) as? [String: Any]
        XCTAssertTrue(explicit?["gitDelivery"] is NSNull)
        team.gitDelivery = GitPolicy(repository: "example/Viewer", mode: "merge")
        XCTAssertThrowsError(try team.encoded(for: 2))
        XCTAssertThrowsError(try team.encoded(for: 1, gitVersion: 1))
        let data = try team.encoded(for: 2, gitVersion: 1)
        XCTAssertEqual(try JSONDecoder().decode(Config.self, from: data).gitDelivery, team.gitDelivery)
    }

    func testBoundDecision() {
        var task = WorkItem(id: "a", projectId: "b", goal: "", phase: "awaiting_plan", plan: "ready", report: "",
                            revision: 1, updatedAt: 0, createdAt: 0, round: 1)
        XCTAssertEqual(task.decisionAction, "approve")
        task.delivery = GitDelivery(repository: "example/Viewer", mode: "merge", status: "open",
                                    base: base, commit: sha, pushed: sha, pr: 2, passed: true)
        XCTAssertEqual(task.decisionAction, "approveGit")
        task.phase = "awaiting_result"
        XCTAssertEqual(task.decisionAction, "mergeGit")
        task.delivery?.mode = "pr"
        XCTAssertEqual(task.decisionAction, "acceptGit")
        task.delivery?.pushed = base
        XCTAssertNil(task.decisionAction)
        task.delivery?.mode = "merge"
        XCTAssertNil(task.decisionAction)
        task.delivery?.passed = false
        task.delivery?.pushed = sha
        XCTAssertNil(task.decisionAction)
        task.phase = "delivery_failed"
        task.delivery?.retry = "merging"
        XCTAssertEqual(task.decisionAction, "retryGit")
        task.phase = "completed"
        XCTAssertNil(task.decisionAction)
    }

    func testDiffNeverLinksToUnverifiedHostsOrCommits() {
        var info = GitDelivery(repository: "example/Viewer", mode: "merge", base: base, commit: sha, pushed: sha, pr: 17)
        XCTAssertEqual(info.diffURL?.absoluteString, "https://github.com/example/Viewer/compare/\(base)...\(sha)")
        XCTAssertEqual(info.pullURL?.absoluteString, "https://github.com/example/Viewer/pull/17")
        info.pushed = nil
        XCTAssertNil(info.commitURL)
        XCTAssertNil(info.diffURL)
        for name in ["../example", "x/y?z=2", "example.org/x", "x/y\n", "bob@host/name", "x/y/z"] {
            info.repository = name
            XCTAssertNil(info.pullURL)
        }
    }
}
