import Foundation
import UserNotifications
import WidgetKit

extension WorkItem {
    var notificationTitle: String? {
        if phase == "recovering" { return nil }
        if canResume, let recovery = currentRecovery {
            return recovery.needsTime ? "工作时长已用完，可续时继续" : "任务可从上次进度继续"
        }
        switch phase {
        case "awaiting_plan": return "有新方案待审核"
        case "awaiting_result": return "任务完成，等待验收"
        case "delivery_failed": return "Git 交付需要处理"
        case "completed" where delivery?.status == "merged": return "已合并到 dev"
        case "failed": return "任务需要处理"
        default: return nil
        }
    }
}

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
            guard let title = task.notificationTitle else { continue }
            let content = UNMutableNotificationContent()
            content.title = title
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
        let next = snapshot.widgetSummary(at: lastUpdated, pinnedTaskID: pinnedTaskID)
        let old = WidgetSnapshot.load()
        guard old?.deviceName != next.deviceName || old?.decisions != next.decisions ||
              old?.running != next.running || old?.usage != next.usage || old?.activity != next.activity ||
              lastUpdated.timeIntervalSince(old?.updatedAt ?? .distantPast) >= 900 else { return }
        next.save()
        WidgetCenter.shared.reloadAllTimelines()
        #endif
    }
}
