import SwiftUI

@MainActor
final class TeamFeed: ObservableObject {
    @Published private(set) var team: TaskTeam?
    @Published private(set) var error: String?
    @Published private(set) var live = false
    private var scope: Scope?

    struct Scope: Hashable {
        let device: String?
        let task: String
        let round: Int
        let revision: Int
        let active: Bool
        let online: Bool
        let activity: TaskActivity?
        let attempt: Int
    }

    func follow(_ item: WorkItem, key: Scope, store: AgentStore) async {
        let changed = scope?.device != key.device || scope?.task != key.task ||
            team?.round != key.round || team?.revision != key.revision
        if changed {
            team = nil
            error = nil
        }
        if changed || !key.online || !key.active || scope?.activity != key.activity { live = false }
        scope = key
        guard key.active, key.online else { return }
        #if DEBUG && targetEnvironment(simulator)
        if !AgentXPreview.screen.isEmpty {
            team = AgentXPreview.diagram(item)
            live = true
            return
        }
        #endif
        while !Task.isCancelled {
            do {
                let value = try await store.loadTeam(for: item)
                guard !Task.isCancelled, scope == key else { return }
                team = value
                live = true
                error = nil
                // The heartbeat restarts this feed when work resumes.
                if item.needsAction || item.closed || item.phase == "recovering" { return }
            } catch is CancellationError {
                return
            } catch AgentError.stale {
                guard !Task.isCancelled, scope == key else { return }
                live = false
                error = "任务已更新，正在同步"
            } catch {
                guard !Task.isCancelled, scope == key else { return }
                live = false
                self.error = error.localizedDescription
                if case AgentError.message = error { return }
            }
            let remote = key.device.flatMap { store.activeRoute($0) } == .relay
            // The normal state heartbeat already reports who is working. On
            // mobile, that change restarts this task immediately. Between
            // changes the local clock can advance without another roster GET.
            let interval = remote ? (live ? 30 : 8) : 4
            do { try await Task.sleep(for: .seconds(interval)) } catch { return }
        }
    }
}

struct TaskTeamPanel: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.scenePhase) private var phase
    @StateObject private var feed = TeamFeed()
    let item: WorkItem
    @State private var attempt = 0
    @State private var selection: Focus?

    private struct Focus: Identifiable {
        let id: String
    }

    private var scope: TeamFeed.Scope {
        TeamFeed.Scope(device: store.selectedID, task: item.id, round: item.round,
                       revision: item.revision, active: phase == .active,
                       online: store.isOnline, activity: item.activity, attempt: attempt)
    }

    var body: some View {
        let key = scope
        Group {
            if let team = feed.team, team.taskId == item.id, team.round == item.round,
               team.revision == item.revision, !team.members.isEmpty {
                let groups = MemberGroup.chart(team.members)
                VStack(spacing: 0) {
                    header(team.members.count)
                    TeamChart(groups: groups, live: feed.live) { selection = Focus(id: $0) }
                    if !feed.live {
                        warning
                    } else if let member = team.members.first(where: { $0.state == "working" }) {
                        Button { selection = Focus(id: member.role) } label: {
                            TeamNow(member: member,
                                    group: groups.first(where: { $0.role == member.role }))
                        }
                        .buttonStyle(.plain)
                    }
                }
                .background(AXPalette.panel, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .strokeBorder(AXPalette.muted.opacity(0.14), lineWidth: 0.7))
            } else {
                fallback
            }
        }
        .task(id: key) {
            await feed.follow(item, key: key, store: store)
            #if DEBUG && targetEnvironment(simulator)
            if AgentXPreview.screen == "members", feed.team != nil {
                selection = Focus(id: "executor")
            }
            #endif
        }
        .sheet(item: $selection) { choice in
            AgentDirectory(feed: feed, initial: choice.id)
        }
    }

    private func header(_ count: Int) -> some View {
        HStack {
            Text("团队动态")
                .font(.headline)
                .foregroundStyle(AXPalette.ink)
                .accessibilityAddTraits(.isHeader)
            Spacer()
            Button { selection = Focus(id: "all") } label: {
                HStack(spacing: 4) {
                    Text("全部 \(count) 人")
                    Image(systemName: "chevron.right").font(.caption2.bold())
                }
                .font(.subheadline.weight(.medium))
            }
            .foregroundStyle(AXPalette.accent)
        }
        .padding(.horizontal, 17)
        .padding(.top, 16)
        .padding(.bottom, 4)
    }

    private var warning: some View {
        HStack(spacing: 8) {
            Image(systemName: "clock.arrow.circlepath")
            let unavailable = store.isReconnecting ? "重连中" : "离线"
            Text(store.isOnline ? (feed.error ?? "正在更新") : "\(unavailable) · 上次同步的成员状态")
                .frame(maxWidth: .infinity, alignment: .leading)
            if store.isOnline && feed.error != nil {
                Button("重试") { attempt += 1 }.foregroundStyle(AXPalette.accent)
            }
        }
        .foregroundStyle(AXPalette.muted)
        .font(.footnote)
        .padding(14)
    }

    private var fallback: some View {
        VStack(alignment: .leading, spacing: 9) {
            if let activity = item.activity, store.isOnline { AgentProgress(activity: activity) }
            if feed.error != nil || !store.isOnline {
                warning
            } else {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在同步团队").font(.footnote).foregroundStyle(AXPalette.muted)
                }
            }
        }
        .axPanel()
    }
}

private struct TeamChart: View {
    let groups: [MemberGroup]
    let live: Bool
    let open: (String) -> Void

    private var head: MemberGroup? { groups.first { $0.role == "lead" } }
    private var reports: [MemberGroup] { groups.filter { $0.role != "lead" } }

    var body: some View {
        VStack(spacing: 0) {
            if let head, let member = head.focus {
                Button { open("lead") } label: {
                    HStack(spacing: 8) {
                        member.portrait(66, live: live)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(member.displayName)
                                .font(.subheadline.bold()).foregroundStyle(AXPalette.ink)
                                .lineLimit(1).minimumScaleFactor(0.8)
                            Text(head.members.count > 1 ? "\(member.job) · \(head.members.count) 人" : member.job)
                                .font(.caption.weight(.medium))
                                .foregroundStyle(AXPalette.muted)
                        }
                        if live {
                            Image(systemName: member.stateIcon)
                                .font(.footnote.bold())
                                .foregroundStyle(member.stateColor)
                                .accessibilityLabel(member.statusText)
                        }
                    }
                    .padding(.trailing, 12)
                    .padding(.leading, 3)
                    .background(AXPalette.accent.opacity(head.working && live ? 0.11 : 0.045),
                                in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
            }
            if !reports.isEmpty {
                TeamBranches(count: reports.count,
                             active: live ? reports.firstIndex { $0.working } : nil)
                    .frame(height: 26)
                    .accessibilityHidden(true)
                HStack(alignment: .top, spacing: 0) {
                    ForEach(reports) { group in
                        if let member = group.focus {
                            Button { open(group.role) } label: {
                                branch(group, member)
                            }
                            .buttonStyle(.plain)
                            .frame(maxWidth: .infinity)
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 9)
        .padding(.top, 9)
        .padding(.bottom, 17)
    }

    private func branch(_ group: MemberGroup, _ member: AgentMember) -> some View {
        let active = live && group.working
        return VStack(spacing: 4) {
            ZStack(alignment: .bottomTrailing) {
                member.portrait(reports.count > 4 ? 48 : 57, live: live)
                    .background(AXPalette.accent.opacity(active ? 0.11 : 0.035), in: Circle())
                    .overlay(Circle().strokeBorder(AXPalette.accent.opacity(active ? 0.62 : 0), lineWidth: 1.5))
                if live {
                    Image(systemName: member.stateIcon)
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(member.stateColor)
                        .frame(width: 17, height: 17)
                        .background(AXPalette.panel, in: Circle())
                        .accessibilityLabel(member.statusText)
                }
            }
            Text(member.displayName)
                .font(.caption.weight(.semibold))
                .lineLimit(1).minimumScaleFactor(0.72)
                .foregroundStyle(active ? AXPalette.accent : AXPalette.ink)
            Text(group.members.count == 1 ? group.label : "\(group.label) · \(group.members.count)")
                .font(.caption2.weight(.medium))
                .lineLimit(1).minimumScaleFactor(0.8)
                .foregroundStyle(AXPalette.muted)
        }
        .frame(maxWidth: .infinity)
        .contentShape(Rectangle())
    }
}

private struct TeamBranches: View {
    let count: Int
    let active: Int?

    var body: some View {
        Canvas { context, size in
            let middle = size.width / 2
            let lane = size.width / CGFloat(max(count, 1))
            let y = size.height / 2
            let style = StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round)
            func branch(_ index: Int) -> Path {
                let x = (CGFloat(index) + 0.5) * lane
                let offset = min(7, abs(x - middle) / 2) * (x < middle ? -1 : 1)
                return Path { path in
                    path.move(to: CGPoint(x: middle, y: 0))
                    path.addLine(to: CGPoint(x: middle, y: y))
                    path.addLine(to: CGPoint(x: x - offset, y: y))
                    path.addQuadCurve(to: CGPoint(x: x, y: y + 7), control: CGPoint(x: x, y: y))
                    path.addLine(to: CGPoint(x: x, y: size.height))
                }
            }
            var all = Path()
            for index in 0..<count { all.addPath(branch(index)) }
            context.stroke(all, with: .color(AXPalette.muted.opacity(0.32)), style: style)
            if let active {
                context.stroke(branch(active), with: .color(AXPalette.accent.opacity(0.85)), style: style)
            }
            let point = CGRect(x: middle - 3.2, y: y - 3.2, width: 6.4, height: 6.4)
            context.fill(Path(ellipseIn: point), with: .color(active == nil ? AXPalette.muted : AXPalette.accent))
        }
    }
}

private struct TeamNow: View {
    let member: AgentMember
    let group: MemberGroup?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "waveform")
                Text("\(member.displayName) · \(member.stage)")
                    .lineLimit(1).minimumScaleFactor(0.8)
                Spacer(minLength: 0)
                AgentClockLabel(member: member, live: true)
                    .font(.caption.weight(.medium))
                    .layoutPriority(1)
            }
            .font(.subheadline.bold())
            .foregroundStyle(AXPalette.accent)
            if !member.detail.isEmpty {
                Text(member.detail)
                    .font(.subheadline)
                    .lineLimit(3)
                    .multilineTextAlignment(.leading)
                    .foregroundStyle(AXPalette.ink)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Text(member.title.isEmpty ? member.tool : "\(member.tool) · \(member.title)")
                    .lineLimit(1)
                Spacer(minLength: 4)
                if let group, group.members.count > 1 {
                    Text("\(group.label)完成 \(group.finished)/\(group.members.count) 人")
                        .monospacedDigit().layoutPriority(1)
                }
            }
            .font(.caption)
            .foregroundStyle(AXPalette.muted)
        }
        .padding(13)
        .background(AXPalette.accent.opacity(0.065), in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .padding(.horizontal, 11)
        .padding(.bottom, 11)
        .accessibilityElement(children: .combine)
    }
}
