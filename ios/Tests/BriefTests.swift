import XCTest
@testable import AgentX

final class BriefTests: XCTestCase {
    func testInterpreterIsIndependentAndBackwardCompatible() throws {
        let lead = RoleBinding(harness: "codex", model: "", effort: "", title: "统筹", instructions: "规划")
        var team = Config(lead: lead, supervisors: [lead], executors: [lead], scout: lead,
                          minutes: 30, schedule: Schedule(unit: "off", every: 1))
        XCTAssertEqual(team[.interpreter], [lead.toolSettings])
        XCTAssertEqual(TeamStage.interpreter.limit(extended: true), 1)
        XCTAssertNoThrow(try team.encoded(for: 2))
        team[.interpreter] = [RoleBinding(harness: "agy", model: "", effort: "high")]
        XCTAssertEqual(team.lead, lead)
        XCTAssertThrowsError(try team.encoded(for: 2))
        let saved = try JSONDecoder().decode(Config.self, from: team.encoded(for: 3))
        XCTAssertEqual(saved.interpreter?.harness, "agy")
        XCTAssertEqual(Costume.allCases.count, 12)
    }

    func testBriefCannotGrantApprovalOrPersistAcrossStages() {
        var task = WorkItem(id: "t", projectId: "p", goal: "提速", phase: "awaiting_plan",
                            plan: "草案", report: "", revision: 4, updatedAt: 1, createdAt: 0, round: 1,
                            brief: DecisionBrief(stage: "plan", headline: "拖动更快", tradeoff: "按需加载",
                                                 risk: "预览较粗", passes: 4))
        XCTAssertEqual(task.decisionPrompt, "是否批准按方案执行？")
        task.phase = "internal_hold"
        XCTAssertNil(task.currentBrief)
        XCTAssertNil(task.decisionAction)
        XCTAssertFalse(task.needsAction)
        task.phase = "awaiting_result"
        XCTAssertNil(task.currentBrief)
        task.phase = "executing"
        XCTAssertNil(task.decisionAction)
    }
}
