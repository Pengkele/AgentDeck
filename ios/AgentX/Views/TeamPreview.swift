#if DEBUG && targetEnvironment(simulator)
import SwiftUI

extension AgentXPreview {
    static func diagram(_ item: WorkItem) -> TaskTeam {
        let running = item.id == "working"
        let now = Int(Date().timeIntervalSince1970)
        let rows = [
            AgentMember(role: "lead", number: 1, title: "项目统筹", harness: "codex",
                        model: "", effort: "high", state: "done", step: "draft",
                        detail: "已提交方案和验收标准", calls: 1, elapsedSeconds: 132,
                        tokens: 7_188, nickname: "图灵", nameCategory: "科学家", costume: 0),
            AgentMember(role: "scout", number: 1, title: "前沿跟踪", harness: "agy",
                        model: "", effort: "high", state: "done", step: "survey",
                        detail: "已提交调研建议", calls: 1, elapsedSeconds: 105,
                        tokens: 3_948, nickname: "阿黛尔", nameCategory: "歌手", costume: 4),
            AgentMember(role: "supervisor", number: 1, title: "方案审核", harness: "agy",
                        model: "", effort: "high", state: running ? "queued" : "done", step: "review",
                        detail: running ? "等待复核执行结果" : "已通过方案",
                        calls: 1, elapsedSeconds: 120, tokens: 2_560,
                        nickname: "乔丹", nameCategory: "球星"),
            AgentMember(role: "executor", number: 1, title: "增量索引", harness: "claude",
                        model: "deepseek-v4", effort: "medium", state: running ? "done" : "queued",
                        step: running ? "execute" : "", detail: running ? "已完成 · 只索引本次发生变更的文件" : "等待用户批准",
                        calls: running ? 1 : 0, elapsedSeconds: running ? 168 : 0,
                        updatedAt: running ? now - 105 : nil, tokens: running ? 4_939 : nil,
                        nickname: "莫奈", nameCategory: "艺术家", costume: 6),
            AgentMember(role: "executor", number: 2, title: "缓存优化", harness: "codex",
                        model: "", effort: "high", state: running ? "working" : "queued",
                        step: running ? "execute" : "", detail: running ? "为已索引文件复用缓存，减少重复读取。" : "等待用户批准",
                        calls: 0, elapsedSeconds: 0, startedAt: running ? now - 90 : nil,
                        nickname: "梅西", nameCategory: "球星", costume: 9),
            AgentMember(role: "executor", number: 3, title: "搜索排序", harness: "codex",
                        model: "", effort: "high", state: "queued", step: "",
                        detail: running ? "保留搜索结果的排序规则" : "等待用户批准", calls: 0, elapsedSeconds: 0,
                        nickname: "林肯", nameCategory: "政要", costume: 5),
            AgentMember(role: "acceptor", number: 1, title: "回归测试", harness: "agy",
                        model: "", effort: "high", state: "queued", step: "",
                        detail: "等待复核执行结果", calls: 0, elapsedSeconds: 0,
                        nickname: "居里夫人", nameCategory: "科学家", costume: 50),
            AgentMember(role: "interpreter", number: 1, title: "翻译员", harness: "codex",
                        model: "", effort: "", state: "done", step: "interpret",
                        detail: "已整理方案简报", calls: 1, elapsedSeconds: 12, tokens: 662,
                        nickname: "披头士", nameCategory: "乐队", costume: 8)
        ]
        return TaskTeam(taskId: item.id, revision: item.revision, round: item.round, phase: item.phase, members: rows)
    }
}

/// Simulator contact sheet of the original cast and new costume families.
struct AnimalGallery: View {
    private struct Animal: Identifiable {
        let id: String
        let title: String
        let role: String
        let number: Int
        let step: String
        var costume: Int? = nil
    }

    private let cast = [
        Animal(id: "lion", title: "负责人", role: "lead", number: 1, step: "draft"),
        Animal(id: "owl", title: "监督", role: "supervisor", number: 1, step: "review"),
        Animal(id: "cow", title: "执行", role: "executor", number: 1, step: "execute"),
        Animal(id: "pony", title: "执行", role: "executor", number: 2, step: "execute"),
        Animal(id: "fox", title: "调研", role: "scout", number: 1, step: "survey"),
        Animal(id: "panda", title: "验收", role: "acceptor", number: 1, step: "verify")
    ] + ["机甲", "探测器", "元素", "字母", "轨道", "特工", "乐手", "晶体", "精灵", "终端", "火种", "磁极"]
        .enumerated().map { n, name in
            Animal(id: "style-\(n)", title: name, role: "interpreter", number: n + 1,
                   step: "interpret", costume: n + 16 * (n + 1))
        }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("AgentX").font(.system(size: 28, weight: .bold, design: .rounded))
                .foregroundStyle(AXPalette.ink)
            Text("团队成员").font(.headline).foregroundStyle(AXPalette.muted)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 3), spacing: 7) {
                ForEach(cast) { row in
                    VStack(spacing: 1) {
                        AgentMascot(role: row.role, number: row.number, state: "working", step: row.step, costume: row.costume)
                            .frame(width: 76, height: 76)
                        Text(row.title).font(.subheadline.weight(.semibold)).foregroundStyle(AXPalette.ink)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
                    .background(AXPalette.panel, in: RoundedRectangle(cornerRadius: 23))
                }
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(AXBackdrop())
    }
}
#endif
