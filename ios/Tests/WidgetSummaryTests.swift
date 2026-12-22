import Foundation
import XCTest
@testable import AgentX

final class WidgetSummaryTests: XCTestCase {
    private let time = Date(timeIntervalSince1970: 1_000)

    private func item(_ phase: String, at timestamp: Int, actorName: String? = nil) -> WorkItem {
        let actor = actorName.map {
            TaskActivity(role: "executor", number: 2, count: 4, title: $0, harness: "codex",
                         step: "execute", round: 2, startedAt: timestamp)
        }
        return WorkItem(id: "private-task-\(timestamp)", projectId: "private-project-id",
                        goal: "private-task-goal", phase: phase, plan: "private-plan",
                        report: "private-report", revision: 1, updatedAt: timestamp, createdAt: 1,
                        round: 2, activity: actor)
    }

    private func device(_ tasks: [WorkItem] = [], usage: [Usage] = []) -> Snapshot {
        let project = Project(id: "private-project-id", name: "MAGIX", path: "D:/private-path",
                              harnesses: ["codex"], updatedAt: 200, config: nil)
        return Snapshot(deviceId: "private-id", name: "Notebook", version: "2.1.0",
                        protocolVersion: 1, updatedAt: 900, harnesses: [], projects: [project],
                        tasks: tasks, usage: usage, urls: ["https://private.local"])
    }

    func testPinCanTrackCompletedTaskWithoutSharingItsID() throws {
        var closed = item("completed", at: 101)
        closed.tokens = 84_721
        let current = item("executing", at: 120, actorName: "验收")
        let state = device([current, closed])
        let pinned = state.widgetSummary(at: time, pinnedTaskID: closed.id)
        XCTAssertEqual(pinned.running, 1)
        XCTAssertEqual(pinned.activity?.phase, "completed")
        XCTAssertEqual(pinned.activity?.tokens, 84_721)
        XCTAssertEqual(pinned.activity?.pinned, true)
        XCTAssertFalse(String(decoding: try JSONEncoder().encode(pinned), as: UTF8.self).contains("private"))
        let fallback = state.widgetSummary(at: time, pinnedTaskID: "absent")
        XCTAssertEqual(fallback.activity?.phase, "executing")
        XCTAssertNotEqual(fallback.activity?.pinned, true)
        XCTAssertNil(fallback.activity?.tokens)
    }

    func testLatestRunningMemberWinsWithoutLeakingTaskOrModelDetails() throws {
        var executing = item("executing", at: 600, actorName: "客户端")
        executing.tokens = 1_234
        executing.tokenBreakdown = [
            TaskTokenUsage(role: "executor", number: 2, harness: "codex",
                           model: "private-model", tokens: 1_234, calls: 2)
        ]
        let state = device([item("awaiting_plan", at: 900), executing,
                            item("executing", at: 550, actorName: "早期成员")])
        let data = try JSONEncoder().encode(state)
        let current = try AgentStore.decodeSnapshot(data, expectedID: state.deviceId)
        XCTAssertEqual(current.tasks[1].tokenBreakdown?.first?.calls, 2)
        let summary = current.widgetSummary(at: time)
        XCTAssertEqual(summary.decisions, 1)
        XCTAssertEqual(summary.running, 2)
        let activity = try XCTUnwrap(summary.activity)
        XCTAssertEqual(activity.project, "MAGIX")
        XCTAssertEqual(activity.role, "执行")
        XCTAssertEqual(activity.step, "执行方案")
        XCTAssertEqual(activity.number, 2)
        XCTAssertEqual(activity.count, 4)
        XCTAssertEqual(activity.title, "客户端")
        XCTAssertEqual(activity.round, 2)
        XCTAssertEqual(activity.startedAt, 600)
        XCTAssertEqual(activity.tokens, 1_234)
        let encoded = String(decoding: try JSONEncoder().encode(summary), as: UTF8.self)
        XCTAssertFalse(encoded.contains("private"))
        XCTAssertFalse(encoded.contains("tokenBreakdown"))
    }

    func testSafeTaskNicknameMatchesTheTeamAndRetainsRole() {
        var active = item("executing", at: 600, actorName: "缓存优化")
        active.activity?.nickname = "阿黛尔"
        let widget = device([active]).widgetSummary(at: time)
        XCTAssertEqual(widget.activity?.role, "执行")
        XCTAssertEqual(widget.activity?.title, "阿黛尔")
        active.activity?.nickname = "https://private.invalid"
        XCTAssertEqual(device([active]).widgetSummary(at: time).activity?.title, "缓存优化")
    }

    func testWaitingAndLegacyTasksRetainUnknownUsage() throws {
        let plan = item("awaiting_plan", at: 700)
        let result = item("awaiting_result", at: 900)
        let summary = device([plan, result, item("completed", at: 999)]).widgetSummary(at: time)
        XCTAssertEqual(summary.decisions, 2)
        XCTAssertEqual(summary.activity?.phase, "awaiting_result")
        XCTAssertEqual(summary.activity?.role, "")
        XCTAssertNil(summary.activity?.tokens)
        XCTAssertNil(device().widgetSummary(at: time).activity)
        let old = Data(#"{"updatedAt":1,"deviceName":"Old","decisions":1,"running":0,"usage":[{"id":"0","name":"Codex","detail":"5 h","remaining":0.5}]}"#.utf8)
        let decoded = try JSONDecoder().decode(WidgetSnapshot.self, from: old)
        XCTAssertNil(decoded.activity)
        XCTAssertNil(decoded.usage.first?.tokens)
        XCTAssertNil(decoded.usage.first?.cost)
    }

    func testEachQuotaAndTokenWindowHasItsOwnSource() throws {
        let rows = [
            Usage(harness: "codex", label: "5 小时", usedPercent: 75,
                  resetsAt: 1_500, tokens: nil, cost: nil, detail: "private-account"),
            Usage(harness: "codex", label: "每周", usedPercent: 10,
                  resetsAt: 1_600, tokens: nil, cost: nil, detail: "private-account"),
            Usage(harness: "claude", label: "最近会话", usedPercent: nil,
                  resetsAt: nil, tokens: 500, cost: 0.25, detail: "private-model"),
            Usage(harness: "claude", label: "AgentX · 7 天", usedPercent: nil,
                  resetsAt: nil, tokens: 20_000, cost: nil, detail: "private-source"),
            Usage(harness: "agy", label: "5 小时", usedPercent: 5,
                  resetsAt: 980, tokens: nil, cost: nil, detail: "Gemini"),
            Usage(harness: "agy", label: "未知", usedPercent: nil,
                  resetsAt: nil, tokens: nil, cost: nil, detail: "private-path")
        ]
        var task = item("verifying", at: 650, actorName: "D:/private")
        task.tokens = 60
        var state = device([task], usage: rows)
        state.projects[0].name = "D:/private"
        let summary = state.widgetSummary(at: time)
        XCTAssertEqual(summary.usage.count, 6)
        XCTAssertEqual(summary.usage[0].remaining, 0.25)
        XCTAssertEqual(summary.usage[1].remaining, 0.9)
        XCTAssertEqual(summary.usage[2].tokens, 500)
        XCTAssertEqual(summary.usage[2].cost, 0.25)
        XCTAssertEqual(summary.usage[2].detail, "最近会话")
        XCTAssertEqual(summary.usage[3].tokens, 20_000)
        XCTAssertEqual(summary.usage[3].detail, "AgentX · 7 天")
        XCTAssertNil(summary.usage[4].remaining)
        XCTAssertEqual(summary.usage[5].detail, "未上报")
        XCTAssertNil(summary.usage[5].tokens)
        XCTAssertEqual(summary.activity?.tokens, 60)
        XCTAssertEqual(summary.activity?.title, "")
        let data = try JSONEncoder().encode(summary)
        XCTAssertFalse(String(decoding: data, as: UTF8.self).contains("private"))
    }
}
