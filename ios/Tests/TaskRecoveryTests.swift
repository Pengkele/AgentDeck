import Foundation
import XCTest
@testable import AgentX

final class TaskRecoveryTests: XCTestCase {
    private func item() -> WorkItem {
        WorkItem(id: "t", projectId: "p", goal: "private goal", phase: "recovering",
                 plan: "private plan", report: "", revision: 10, updatedAt: 100, createdAt: 0,
                 round: 3, recovery: TaskRecovery(stage: "verifying", reason: "private reason",
                                                 retryAt: 140, canResume: true, needsTime: false))
    }

    private func summary(_ task: WorkItem) -> WidgetSnapshot {
        Snapshot(deviceId: "d", name: "Windows", version: "2.2.2", protocolVersion: 1,
                 updatedAt: 100, harnesses: [], projects: [], tasks: [task], usage: [])
            .widgetSummary(at: Date(timeIntervalSince1970: 105))
    }

    func testScheduledRetryIsActiveAndSilentEvenWhenManualResumeIsOffered() throws {
        let task = try JSONDecoder().decode(WorkItem.self, from: JSONEncoder().encode(item()))
        XCTAssertEqual(task.currentRecovery?.retryDate, Date(timeIntervalSince1970: 140))
        XCTAssertEqual(task.currentRecovery?.stageLabel, "测试验收")
        XCTAssertEqual(task.status, "自动恢复中")
        XCTAssertFalse(task.needsAction)
        XCTAssertFalse(task.closed)
        XCTAssertFalse(task.canRequestRevision)
        XCTAssertNil(task.notificationTitle)
        XCTAssertTrue(task.canCancel)
        XCTAssertEqual(task.decisionAction, "resume")
        XCTAssertFalse(task.missingDecisionText)

        let widget = summary(task)
        XCTAssertEqual(widget.decisions, 0)
        XCTAssertEqual(widget.running, 1)
        XCTAssertEqual(widget.activity?.phase, "recovering")
        XCTAssertFalse(String(decoding: try JSONEncoder().encode(widget), as: UTF8.self).contains("private"))
    }

    func testManualRecoveryUsesOriginalTaskWithNoReplacementProposalOrReport() throws {
        var task = item()
        task.phase = "internal_hold"
        task.recovery?.retryAt = nil
        let data = try JSONEncoder().encode(task)
        let decoded = try JSONDecoder().decode(WorkItem.self, from: data)
        XCTAssertNil(decoded.currentRecovery?.retryDate)
        XCTAssertTrue(decoded.needsAction)
        XCTAssertFalse(decoded.canRequestRevision)
        XCTAssertEqual(decoded.decisionAction, "resume")
        XCTAssertEqual(decoded.decisionTitle, "继续原任务")
        XCTAssertFalse(decoded.missingDecisionText)
        XCTAssertEqual(summary(decoded).activity?.phase, "resumable")

        task.phase = "failed"
        task.recovery?.needsTime = true
        XCTAssertTrue(task.needsAction)
        XCTAssertEqual(task.decisionAction, "resume")
        XCTAssertEqual(task.decisionTitle, "续时并继续")
        XCTAssertFalse(task.missingDecisionText)
        XCTAssertTrue(try XCTUnwrap(task.notificationTitle).contains("续时"))
        XCTAssertEqual(summary(task).activity?.phase, "needs_time")
        XCTAssertEqual(summary(task).decisions, 1)
        XCTAssertEqual(summary(task).running, 0)
    }

    func testGitRecoveryCannotSubstituteForAcceptanceOrRetryAnUnconfirmedMerge() {
        var task = item()
        task.delivery = GitDelivery(repository: "example/Viewer", mode: "merge", status: "merging",
                                    passed: true, retry: "merging")
        task.recovery?.stage = "merging"
        task.recovery?.canResume = false
        XCTAssertTrue(task.canCancel)
        XCTAssertNil(task.decisionAction)
        XCTAssertNil(task.notificationTitle)
        XCTAssertFalse(task.needsAction)

        task.recovery?.canResume = true  // stale recovery field after a transition
        XCTAssertNil(task.decisionAction)
        for phase in ["delivering", "merging", "cancelled", "completed"] {
            task.phase = phase
            XCTAssertNil(task.currentRecovery)
            XCTAssertNil(task.decisionAction)
            XCTAssertFalse(task.canCancel)
        }
        task.phase = "awaiting_result"
        XCTAssertNil(task.currentRecovery)
        XCTAssertNil(task.decisionAction)
        task.phase = "awaiting_plan"
        XCTAssertEqual(task.decisionAction, "approveGit")
        task.plan = ""
        XCTAssertTrue(task.missingDecisionText)
    }

    func testOldHostAndUnknownStageDoNotGrantRecovery() throws {
        var task = item()
        task.phase = "future_phase"
        XCTAssertNil(task.currentRecovery)
        XCTAssertNil(task.decisionAction)
        task.phase = "internal_hold"
        task.recovery?.stage = "future_stage"
        XCTAssertNil(task.decisionAction)
        task.recovery = nil
        let legacy = try JSONDecoder().decode(WorkItem.self, from: JSONEncoder().encode(task))
        XCTAssertFalse(legacy.needsAction)
        XCTAssertNil(legacy.decisionAction)
        XCTAssertNil(legacy.notificationTitle)
        task.phase = "failed"
        XCTAssertEqual(task.decisionAction, "retry")
        XCTAssertEqual(task.decisionTitle, "重新拟案")
    }
}
