import SwiftUI

struct UsageView: View {
    @EnvironmentObject private var store: AgentStore
    @State private var error: String?

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 15) {
                ConnectionNote()
                if let state = store.snapshot {
                    let tools = state.harnesses
                    ForEach(tools) { tool in
                        UsagePanel(tool: tool, rows: state.usage.filter { $0.harness == tool.id })
                    }
                    if tools.isEmpty {
                        ContentUnavailableView("未发现可用工具", systemImage: "chart.bar")
                    }
                    if let date = store.lastUpdated, store.isOnline {
                        Text("同步于 \(date.formatted(date: .omitted, time: .shortened))")
                            .font(.caption)
                            .foregroundStyle(AXPalette.muted)
                            .frame(maxWidth: .infinity, alignment: .center)
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 10)
        }
        .navigationTitle("用量")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { DeviceMenu() }
        }
        .axPage()
        .refreshable {
            do { try await store.refresh(rescan: store.canWrite) }
            catch { self.error = error.localizedDescription }
        }
        .axError($error)
    }
}

private struct UsagePanel: View {
    let tool: Harness
    let rows: [Usage]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                Text(tool.name)
                    .font(.headline)
                    .foregroundStyle(AXPalette.ink)
                Spacer(minLength: 1)
                if !tool.auth.isEmpty { StatusPill(tool.auth) }
            }
            if rows.isEmpty {
                Text(tool.reason.isEmpty ? "暂未获取到用量" : tool.reason)
                    .font(.footnote)
                    .foregroundStyle(AXPalette.muted)
            } else {
                // Some providers have multiple models sharing the same quota window label.
                ForEach(rows.indices, id: \.self) { index in
                    if index > 0 { Divider() }
                    entry(rows[index])
                }
            }
        }
        .axPanel()
    }

    private func entry(_ row: Usage) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .firstTextBaseline) {
                Text(row.label)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(AXPalette.ink)
                Spacer()
                if let percent = row.usedPercent {
                    Text("已用 \(percent.formatted(.number.precision(.fractionLength(0...1))))%")
                        .font(.system(.subheadline, design: .rounded, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(percent >= 90 ? AXPalette.caution : AXPalette.ink)
                }
            }
            if let percent = row.usedPercent {
                ProgressView(value: min(100, max(0, percent)), total: 100)
                    .tint(percent >= 90 ? AXPalette.caution : AXPalette.accent)
                    .accessibilityHidden(true)
            }
            if row.tokens != nil || row.cost != nil {
                ViewThatFits(in: .horizontal) {
                    HStack { spend(row) }
                    VStack(alignment: .leading) { spend(row) }
                }
                .font(.system(.title3, design: .rounded, weight: .semibold))
                .monospacedDigit()
                .foregroundStyle(AXPalette.ink)
            }
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                if !row.detail.isEmpty { Text(row.detail) }
                if let epoch = row.resetsAt {
                    let date = Date(timeIntervalSince1970: TimeInterval(epoch))
                    Spacer(minLength: 0)
                    Text("\(date, format: .dateTime.month().day().hour().minute()) 重置")
                }
            }
            .font(.caption)
            .foregroundStyle(AXPalette.muted)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private func spend(_ row: Usage) -> some View {
        if let total = row.tokens {
            Text("\(total.formatted()) tokens")
        }
        if let cost = row.cost {
            Text(cost.formatted(.currency(code: "USD").precision(.fractionLength(2...5))))
        }
    }
}
