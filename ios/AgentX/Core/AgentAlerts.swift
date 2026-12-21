import Foundation
import UserNotifications
import WidgetKit

final class AgentAlerts: NSObject, UNUserNotificationCenterDelegate {
    @MainActor private static let shared = AgentAlerts()
    @MainActor private weak var store: AgentStore?
    private static var enabled: Bool {
        UserDefaults.standard.object(forKey: "agentx.notificationsEnabled") as? Bool ?? true
    }

    @MainActor static func install(on store: AgentStore) {
        shared.store = store
        UNUserNotificationCenter.current().delegate = shared
    }

    static func askPermission() async {
        guard enabled else { return }
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        if settings.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound])
        }
    }

    private static func key(_ id: String, _ task: WorkItem) -> String {
        "agentx.\(id).\(task.id)"
    }

    static func remove(deviceID: String, tasks: [WorkItem]) {
        let keys = tasks.map { key(deviceID, $0) }
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: keys)
        center.removeDeliveredNotifications(withIdentifiers: keys)
    }

    static func compare(old: Snapshot, new: Snapshot) {
        let previous = Dictionary(old.tasks.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let current = Set(new.tasks.map(\.id))
        let changed = new.tasks.filter {
            previous[$0.id]?.phase != $0.phase || previous[$0.id]?.revision != $0.revision
        }
        remove(deviceID: new.deviceId, tasks: changed + old.tasks.filter { !current.contains($0.id) })
        guard enabled else { return }
        for task in changed {
            let content = UNMutableNotificationContent()
            switch task.phase {
            case "awaiting_plan": content.title = "有新方案待审核"
            case "awaiting_result": content.title = "任务完成，等待验收"
            case "failed": content.title = "任务需要处理"
            default: continue
            }
            // Keep prompts, plans, results and file paths off the lock screen.
            let project = new.projects.first { $0.id == task.projectId }?.name
            content.body = [new.name, project].compactMap { $0 }.joined(separator: " · ")
            content.sound = .default
            content.threadIdentifier = new.deviceId
            content.userInfo = ["deviceID": new.deviceId, "taskID": task.id]
            let request = UNNotificationRequest(identifier: key(new.deviceId, task),
                                                content: content, trigger: nil)
            UNUserNotificationCenter.current().add(request, withCompletionHandler: nil)
        }
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        Self.enabled ? [.banner, .sound] : []
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse
    ) async {
        let info = response.notification.request.content.userInfo
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier,
              let id = info["deviceID"] as? String, let task = info["taskID"] as? String else { return }
        await MainActor.run {
            self.store?.notificationRoute = NotificationRoute(deviceID: id, taskID: task)
        }
    }
}

extension AgentStore {
    func updateWidget() {
        #if SHARED_WIDGETS
        guard let snapshot, let lastUpdated, snapshot.protocolVersion == 1 else {
            WidgetSnapshot.clear()
            WidgetCenter.shared.reloadAllTimelines()
            return
        }
        let usage = snapshot.usage.map { item in
            var name = snapshot.harnesses.first { $0.id == item.harness }?.name ?? item.harness
            if item.harness == "agy" {
                if item.detail.contains("Gemini") { name = "agy · Gemini" }
                if item.detail.contains("Claude") { name = "agy · Claude" }
            }
            let remaining = item.usedPercent.map { max(0, min(1, 1 - $0 / 100)) }
            var parts: [String] = []
            if let remaining {
                parts.append(String(item.label.prefix(12)))
                parts.append("余 \(Int((100 * remaining).rounded()))%")
            } else if let cost = item.cost {
                parts.append(cost.formatted(.currency(code: "USD")))
            } else if let tokens = item.tokens {
                parts.append(tokens.formatted(.number.notation(.compactName)) + " tokens")
            } else {
                parts.append("暂无数据")
            }
            let detail = parts.filter { !$0.isEmpty }.joined(separator: " · ")
            return WidgetUsage(id: item.id, name: name, detail: detail, remaining: remaining)
        }
        let decisions = snapshot.tasks.filter {
            ["awaiting_plan", "awaiting_result", "failed"].contains($0.phase)
        }.count
        let running = snapshot.tasks.filter {
            ["research", "planning", "executing", "verifying"].contains($0.phase)
        }.count
        let next = WidgetSnapshot(updatedAt: lastUpdated, deviceName: snapshot.name,
                                  decisions: decisions, running: running, usage: usage)
        let old = WidgetSnapshot.load()
        guard old?.deviceName != next.deviceName || old?.decisions != decisions ||
              old?.running != running || old?.usage != usage ||
              lastUpdated.timeIntervalSince(old?.updatedAt ?? .distantPast) >= 900 else { return }
        next.save()
        WidgetCenter.shared.reloadAllTimelines()
        #endif
    }
}
