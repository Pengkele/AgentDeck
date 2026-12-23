import Foundation

extension WorkItem {
    var decisionAction: String? {
        if currentRecovery != nil { return canResume ? "resume" : nil }
        switch phase {
        case "failed": return "retry"
        case "delivery_failed":
            guard let retry = delivery?.retry, ["merging", "delivering"].contains(retry) else { return nil }
            return "retryGit"
        case "awaiting_plan":
            if let delivery {
                return GitPolicy.modes.contains(delivery.mode) ? "approveGit" : nil
            }
            return "approve"
        case "awaiting_result":
            if let delivery { return delivery.resultAction }
            return "accept"
        default: return nil
        }
    }

    var decisionTitle: String? {
        switch decisionAction {
        case "resume": return currentRecovery?.needsTime == true ? "续时并继续" : "继续原任务"
        case "retry": return "重新拟案"
        case "retryGit": return delivery?.retry == "merging" ? "重试合并" : "重试交付"
        case "approve", "approveGit": return "批准执行"
        case "mergeGit": return "验收并合并 dev"
        case "accept", "acceptGit": return "验收完成"
        default: return nil
        }
    }

    var canRequestRevision: Bool {
        phase == "awaiting_plan" || phase == "awaiting_result"
    }

    var missingDecisionText: Bool {
        switch decisionAction {
        case "resume", "retry": return false
        case "approve", "approveGit": return plan.trimmed.isEmpty
        default: return report.trimmed.isEmpty
        }
    }

    var canCancel: Bool {
        !closed && !["delivering", "merging"].contains(phase)
    }
}

struct GitPolicy: Codable, Hashable, Sendable {
    var repository: String
    var mode: String

    static let modes = ["merge", "pr", "push", "commit"]

    static func title(_ mode: String) -> String {
        switch mode {
        case "merge": return "验收后合并到 dev"
        case "pr": return "创建 PR，手动合并"
        case "push": return "推送任务分支"
        case "commit": return "仅提交到本机"
        default: return "请升级应用"
        }
    }
}

struct GitDelivery: Codable, Hashable, Sendable {
    var repository: String
    var mode: String
    var status: String?
    var branch: String?
    var base: String?
    var commit: String?
    var title: String?
    var pushed: String?
    var pr: Int?
    var merged: String?
    var files: Int?
    var additions: Int?
    var deletions: Int?
    var paths: [String]?
    var checks: Int?
    var passed: Bool?
    var error: String?
    var retry: String?
    var workspace: String?

    var completionLabel: String {
        switch status {
        case "merged": return "已合并 dev"
        case "open": return "PR 待手动合并"
        case "pushed": return "已推送"
        case "committed": return "已提交本机"
        case "unchanged": return "无代码变更"
        default: return "已完成"
        }
    }

    var stage: String {
        switch status {
        case "preparing": return "读取 dev"
        case "planning": return "待批准"
        case "working": return "独立开发中"
        case "verified": return "提交中"
        case "merging": return "合并中"
        case "open" where mode == "merge": return "PR 待验收"
        case "reconnecting": return "核对远端"
        case "blocked": return "未交付"
        case "open", "committed", "pushed", "merged", "unchanged": return completionLabel
        default: return "已配置"
        }
    }

    private var root: URL? {
        guard repository.range(of: #"^[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}\z"#,
                               options: .regularExpression) != nil,
              !repository.contains("..") else { return nil }
        return URL(string: "https://github.com/" + repository)
    }

    private func validSHA(_ value: String) -> Bool {
        value.utf8.count == 40 && value.allSatisfy { $0.isASCII && $0.isHexDigit }
    }

    var commitURL: URL? {
        guard let commit, commit == pushed, validSHA(commit) else { return nil }
        return root?.appendingPathComponent("commit").appendingPathComponent(commit)
    }

    var pullURL: URL? {
        guard let pr, pr > 0 else { return nil }
        return root?.appendingPathComponent("pull").appendingPathComponent(String(pr))
    }

    // A PR can advance while the phone is offline. Pin the diff to this result.
    var diffURL: URL? {
        guard let base, let commit, validSHA(base), commitURL != nil else { return nil }
        return root?.appendingPathComponent("compare").appendingPathComponent(base + "..." + commit)
    }

    var resultAction: String? {
        guard passed == true else { return nil }
        if status == "unchanged" { return "acceptGit" }
        guard let commit, validSHA(commit) else { return nil }
        switch (mode, status) {
        case ("commit", "committed"): return "acceptGit"
        case ("push", "pushed") where pushed == commit: return "acceptGit"
        case ("pr", "open") where pullURL != nil && pushed == commit: return "acceptGit"
        case ("merge", "open") where pullURL != nil && pushed == commit: return "mergeGit"
        default: return nil
        }
    }
}
