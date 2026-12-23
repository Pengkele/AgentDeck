import SwiftUI

struct GitPanel: View {
    let data: GitDelivery
    let phase: String

    private var flag: String {
        if phase == "recovering" { return "等待恢复" }
        if phase == "delivery_failed" { return "需处理" }
        if phase == "cancelled" { return "任务已取消" }
        if phase == "failed" { return "已中断" }
        if phase == "planning" { return "拟案中" }
        return data.stage
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("代码交付", systemImage: "arrow.triangle.branch")
                    .font(.headline)
                Spacer()
                StatusPill(flag, color: phase == "delivery_failed" ? AXPalette.danger :
                            (data.status == "merged" ? AXPalette.success : AXPalette.accent))
            }
            Text(verbatim: data.repository)
                .font(.subheadline.weight(.medium)).textSelection(.enabled)
            HStack(spacing: 7) {
                if let branch = data.branch {
                    Text(verbatim: branch)
                        .truncationMode(.middle).lineLimit(1).textSelection(.enabled)
                    Image(systemName: "arrow.right")
                }
                Text("dev").fontWeight(.semibold)
                if let base = data.base { Text(String(base.prefix(7))) }
            }
            .font(.caption.monospaced()).foregroundStyle(AXPalette.muted)
            if let detail = data.error, !detail.isEmpty {
                Text(verbatim: detail).font(.subheadline).foregroundStyle(AXPalette.caution)
            }
            if let count = data.files, data.passed == true {
                Divider()
                if let title = data.title { Text(verbatim: title).font(.subheadline.weight(.medium)) }
                HStack(spacing: 10) {
                    Text("\(count) 个文件")
                    if let plus = data.additions { Text("+\(plus)").foregroundStyle(AXPalette.success) }
                    if let minus = data.deletions { Text("−\(minus)").foregroundStyle(AXPalette.danger) }
                    Spacer()
                    if let checks = data.checks {
                        Label("\(checks) 项通过", systemImage: "checkmark.circle")
                    }
                }
                .font(.caption.monospacedDigit())
                if let paths = data.paths, !paths.isEmpty {
                    DisclosureGroup("变更文件") {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(Array(paths.enumerated()), id: \.offset) { entry in
                                Text(verbatim: entry.element).textSelection(.enabled)
                            }
                            if count > paths.count { Text("另有 \(count - paths.count) 个文件") }
                        }
                        .font(.caption.monospaced()).frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 6)
                    }
                    .font(.subheadline)
                }
            }
            if let commit = data.commit {
                HStack(spacing: 14) {
                    if let url = data.commitURL {
                        Link(String(commit.prefix(7)), destination: url).monospaced()
                    } else {
                        Text(String(commit.prefix(7))).monospaced().textSelection(.enabled)
                    }
                    if let pr = data.pr, let url = data.pullURL {
                        Link("PR #\(pr)", destination: url)
                    }
                    Spacer()
                    if let url = data.diffURL {
                        Link(destination: url) {
                            Label("查看差异", systemImage: "arrow.up.right")
                        }
                    }
                }
                .font(.subheadline.weight(.medium))
            }
            if let workspace = data.workspace, data.mode == "commit" || phase == "delivery_failed" {
                DisclosureGroup("Windows 任务目录") {
                    Text(verbatim: workspace)
                        .font(.caption.monospaced()).textSelection(.enabled)
                        .padding(.top, 6)
                }
                .font(.subheadline)
            }
            if let merged = data.merged {
                Text("远端 dev 已合并 \(String(merged.prefix(7)))，未自动发布。")
                    .font(.footnote).foregroundStyle(AXPalette.muted)
            } else if data.status == "unchanged" {
                Text("没有文件变化，未创建提交或 PR。").font(.footnote).foregroundStyle(AXPalette.muted)
            } else if !["completed", "cancelled"].contains(phase) {
                Text(GitPolicy.title(data.mode)).font(.footnote).foregroundStyle(AXPalette.muted)
            }
        }
        .foregroundStyle(AXPalette.ink)
        .axPanel()
    }
}
