import XCTest
@testable import AgentX

final class TeamPresentationTests: XCTestCase {
    private func row(_ role: String, _ number: Int, _ state: String) -> AgentMember {
        AgentMember(role: role, number: number, title: "测试", harness: "codex", model: "",
                    effort: "", state: state, step: "execute", detail: "测试分工",
                    calls: 2, elapsedSeconds: 78, nickname: "昵称\(number)")
    }

    func testLargeChartKeepsEverySeatAndFollowsActualWorker() {
        let members = ["lead", "scout", "supervisor", "executor", "acceptor"].flatMap { role in
            (1...32).map { n in row(role, n, role == "executor" && n == 16 ? "working" : "queued") }
        }
        let regions = MemberGroup.chart(Array(members.reversed()))
        XCTAssertEqual(regions.count, 5)
        XCTAssertEqual(Set(regions.flatMap(\.members).map(\.id)).count, 160)
        XCTAssertEqual(regions.filter(\.working).map(\.role), ["executor"])
        XCTAssertEqual(regions[3].focus?.number, 16)
        XCTAssertEqual(regions[3].focus?.displayName, "昵称16")
        XCTAssertEqual(regions[3].finished, 0)
        XCTAssertEqual(regions[0].members.first?.job, "负责人")
        XCTAssertEqual(regions[0].members.last?.job, "协同负责人")
    }

    func testEvidenceAndElapsedTimeUseRealValues() {
        var agent = row("acceptor", 1, "done")
        XCTAssertNil(agent.reviewLabel)
        agent.totalChecks = 6
        agent.passedChecks = 5
        XCTAssertEqual(agent.reviewLabel, "5/6 项通过")
        XCTAssertEqual(AgentClockLabel.duration(0), "00:00")
        XCTAssertEqual(AgentClockLabel.duration(80), "01:20")
        XCTAssertEqual(AgentClockLabel.duration(3601), "1:00:01")
        let group = MemberGroup.chart([agent, row("acceptor", 2, "blocked")])[0]
        XCTAssertEqual(group.focus?.number, 2)
        XCTAssertEqual(group.finished, 1)
        XCTAssertFalse(group.working)
    }
}
