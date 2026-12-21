import BackgroundTasks
import Combine
import Foundation
import Network
import UserNotifications

@MainActor
final class AgentStore: ObservableObject {
    @Published private(set) var devices: [PairedDevice] = []
    @Published private(set) var selectedID: String?
    @Published private(set) var snapshots: [String: Snapshot] = [:]
    @Published private(set) var lastSync: [String: Date] = [:]
    @Published private(set) var errors: [String: String] = [:]
    @Published private(set) var onlineIDs: Set<String> = []
    @Published var notificationRoute: NotificationRoute?
    @Published private(set) var widgetPins = UserDefaults.standard.dictionary(
        forKey: "agentx.widgetPins.v1"
    ) as? [String: String] ?? [:]
    @Published private var reads: [String: UUID] = [:]
    @Published private var writes: Set<String> = []
    @Published private var credentials: [String: DeviceCredential] = [:]
    @Published private var connections: [String: DeviceConnection] = [:]
    private var inFlight: [String: Task<DeviceConnection.Reading, Error>] = [:]
    private var foreground: Task<Void, Never>?
    private var polls: [String: Task<Void, Never>] = [:]
    private var network: NWPathMonitor?
    private var nextLocalProbe: [String: Date] = [:]
    private var lastPersisted: [String: Date] = [:]
    private let demo: Bool
    private var unlocked = false

    var snapshot: Snapshot? { selectedID.flatMap { snapshots[$0] } }
    var device: PairedDevice? { devices.first { $0.id == selectedID } }
    var lastUpdated: Date? { selectedID.flatMap { lastSync[$0] } }
    var lastError: String? { errors[selectedID ?? ""] }
    var isOnline: Bool { selectedID.map { onlineIDs.contains($0) } ?? false }
    var isRefreshing: Bool {
        guard let selectedID else { return false }
        return reads[selectedID] != nil || writes.contains(selectedID)
    }
    var canWrite: Bool { isOnline && snapshot?.protocolVersion == 1 }

    var pinnedTaskID: String? { selectedID.flatMap { widgetPins[$0] } }

    func toggleWidgetPin(_ task: String) {
        guard let id = selectedID, snapshot?.tasks.contains(where: { $0.id == task }) == true else { return }
        widgetPins[id] = widgetPins[id] == task ? nil : task
        if !demo { UserDefaults.standard.set(widgetPins, forKey: "agentx.widgetPins.v1") }
        updateWidget()
    }

    func connectionMode(_ id: String) -> ConnectionMode { credentials[id]?.mode ?? .automatic }

    func activeRoute(_ id: String) -> ConnectionMode? {
        guard onlineIDs.contains(id) else { return nil }
        return connections[id]?.mode ?? (demo ? .local : nil)
    }

    func hasRelay(_ id: String) -> Bool {
        if demo { return snapshots[id]?.remote?.enabled == true }
        guard let entry = credentials[id], let value = entry.relayAccess, value != entry.token else {
            return false
        }
        return DeviceConnection.validAccess(value)
    }

    private var reusableAccess: String? {
        for device in devices where hasRelay(device.id) {
            if let value = credentials[device.id]?.relayAccess { return value }
        }
        return nil
    }

    var canReuseRelay: Bool { reusableAccess != nil }

    init() {
        demo = false
    }

    private func restore() async {
        guard !demo, !unlocked else { return }
        do {
            let saved = try await DeviceStorage.restore()
            guard !unlocked else { return }
            for (credential, cache) in saved {
                let id = credential.device.id
                credentials[id] = credential
                devices.append(credential.device)
                if let cache {
                    snapshots[id] = cache.snapshot
                    lastSync[id] = cache.received
                    lastPersisted[id] = cache.received
                }
            }
            if let id = UserDefaults.standard.string(forKey: DeviceStorage.selectionKey), credentials[id] != nil {
                selectedID = id
            } else {
                selectedID = devices.first?.id
            }
            unlocked = true
            errors[""] = nil
        } catch {
            errors[""] = AgentError.credentials.localizedDescription
        }
    }

    #if DEBUG && targetEnvironment(simulator)
    private init(fixtures: [Snapshot]) {
        demo = true
        for value in fixtures {
            let id = value.deviceId
            devices.append(PairedDevice(id: id, name: value.name, urls: ["https://agentx.local:47261"],
                                        fingerprint: String(repeating: "0", count: 64)))
            snapshots[id] = value
            lastSync[id] = Date()
            onlineIDs.insert(id)
        }
        selectedID = devices.first?.id
    }

    static func preview(_ snapshots: [Snapshot]) -> AgentStore {
        AgentStore(fixtures: snapshots)
    }
    #endif

    func start() {
        guard !demo, foreground == nil else { return }
        onlineIDs.removeAll()
        let monitor = NWPathMonitor()
        network = monitor
        monitor.pathUpdateHandler = { [weak self, weak monitor] path in
            Task { @MainActor in
                guard let self, let monitor, self.network === monitor else { return }
                if path.status == .satisfied {
                    self.nextLocalProbe.removeAll()
                    self.pollDevices()
                } else {
                    self.onlineIDs.removeAll()
                }
            }
        }
        monitor.start(queue: .main)
        foreground = Task { [weak self] in
            await self?.restore()
            while !Task.isCancelled {
                self?.pollDevices()
                try? await Task.sleep(for: .seconds(8))
            }
        }
    }

    // Each machine has at most one heartbeat in flight. An unreachable laptop
    // must not delay approval and completion alerts from another computer.
    private func pollDevices() {
        for device in devices {
            let id = device.id
            guard reads[id] == nil, polls[id] == nil, !writes.contains(id) else { continue }
            polls[id] = Task { [weak self] in
                guard !Task.isCancelled else { return }
                try? await self?.fetch(id)
                if !Task.isCancelled { self?.polls[id] = nil }
            }
        }
    }

    func pause() {
        guard !demo else { return }
        foreground?.cancel()
        foreground = nil
        for poll in polls.values { poll.cancel() }
        polls.removeAll()
        network?.cancel()
        network = nil
        onlineIDs.removeAll()
        scheduleRefresh()
    }

    nonisolated static var refreshIdentifier: String {
        // A sideloading tool can rewrite the bundle ID during signing.
        let permits = Bundle.main.object(forInfoDictionaryKey: "BGTaskSchedulerPermittedIdentifiers") as? [String]
        return permits?.first ?? (Bundle.main.bundleIdentifier ?? "com.pengkele.agentdeck.native") + ".refresh"
    }

    private func scheduleRefresh() {
        guard !demo, !devices.isEmpty else { return }
        let request = BGAppRefreshTaskRequest(identifier: Self.refreshIdentifier)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    func backgroundRefresh() async {
        guard !demo else { return }
        await restore()
        scheduleRefresh()
        await syncAll()
    }

    private func syncAll() async {
        await withTaskGroup(of: Void.self) { group in
            for device in devices where !writes.contains(device.id) && reads[device.id] == nil {
                group.addTask { [weak self] in
                    try? await self?.fetch(device.id)
                }
            }
        }
    }

    func select(_ id: String) {
        guard devices.contains(where: { $0.id == id }) else { return }
        selectedID = id
        guard !demo else { return }
        UserDefaults.standard.set(id, forKey: DeviceStorage.selectionKey)
        updateWidget()
        if !onlineIDs.contains(id), reads[id] == nil {
            Task { try? await fetch(id) }
        }
    }

    func pair(_ text: String) async throws {
        struct Result: Decodable { let token: String; let deviceId: String }
        await restore()
        guard !demo, unlocked else { throw AgentError.credentials }
        let code = try PairingCode.parse(text)
        let id = code.deviceId
        if let current = credentials[id], current.device.fingerprint != code.fingerprint {
            throw AgentError.identity
        }
        try lock(id)
        defer { writes.remove(id) }
        let api = try await AgentAPI.reachable(urls: code.urls, pin: code.fingerprint)
        let body = try JSONEncoder().encode(["code": code.code, "clientName": "iPhone"])
        let data = try await api.request("/v1/pair", method: "POST", body: body)
        guard let result = try? JSONDecoder().decode(Result.self, from: data),
              result.deviceId == id, !result.token.isEmpty else { throw AgentError.identity }
        let phone = PairedDevice(id: id, name: code.name,
                                 urls: [api.baseURL] + code.urls.filter { $0 != api.baseURL },
                                 fingerprint: code.fingerprint)
        let saved = DeviceCredential(device: phone, token: result.token)
        do {
            try DeviceStorage.save(saved)
        } catch {
            // Do not leave an orphaned authorization if Keychain rejected the write.
            _ = try? await api.request("/v1/pair", method: "DELETE", token: saved.token)
            throw error
        }
        credentials[id] = saved
        connections[id] = nil
        devices.removeAll { $0.id == id }
        devices.append(phone)
        selectedID = id
        UserDefaults.standard.set(id, forKey: DeviceStorage.selectionKey)
        onlineIDs.remove(id)
        try? await fetch(id, afterWrite: true)
        Task { await AgentAlerts.askPermission() }
    }

    // The preference is a local choice. Even an unreachable service must not
    // prevent switching back from relay-only to direct or automatic.
    func setConnectionMode(_ mode: ConnectionMode, for id: String) async throws {
        guard var current = credentials[id] else { throw AgentError.noDevice }
        guard !writes.contains(id) else { throw AgentError.message("上次操作仍在进行中。") }
        guard mode != .relay || hasRelay(id) else {
            throw AgentError.message("请先在本地连接时设置中继。")
        }
        current.mode = mode
        try DeviceStorage.save(current)
        credentials[id] = current
        stopRead(id)
        connections[id] = nil
        onlineIDs.remove(id)
        errors[id] = nil
        try await fetch(id)
    }

    func configureRelay(_ access: String, for id: String) async throws {
        struct Receipt: Decodable { let enabled: Bool; let access: String? }
        guard var current = credentials[id] else { throw AgentError.noDevice }
        var code = access.trimmingCharacters(in: .whitespacesAndNewlines)
        // Explicit user action only. A new pairing never copies an access code
        // from a different computer without the owner choosing this option.
        if code == "reuse" {
            guard let shared = reusableAccess else {
                throw AgentError.message("没有可复用的中继接入码。")
            }
            code = shared
        }
        guard code != current.token,
              access.isEmpty || code == "automatic" || DeviceConnection.validAccess(code) else {
            throw AgentError.message("中继接入码格式不正确。")
        }
        try lock(id)
        defer { writes.remove(id) }
        // Provisioning is always an explicit pinned *direct* transaction.
        // Resolve the route before the single PUT, even when relay-only is set.
        let (api, data) = try await AgentAPI.localState(current, connected: activeRoute(id) == .local)
        let direct = try Self.decodeSnapshot(data, expectedID: id)
        guard direct.protocolVersion == 1, direct.remote != nil else {
            throw AgentError.message("请先升级 Windows 服务，再设置中继。")
        }
        let body = try JSONEncoder().encode(["access": code])
        let response = try await api.request("/v1/remote", method: "PUT", token: current.token, body: body)
        guard let receipt = try? JSONDecoder().decode(Receipt.self, from: response),
              receipt.enabled == !code.isEmpty else { throw AgentError.invalidResponse }
        if receipt.enabled {
            guard let value = receipt.access, value != current.token, DeviceConnection.validAccess(value),
                  code == "automatic" || value == code
            else { throw AgentError.invalidResponse }
            current.relayAccess = value
        } else {
            current.relayAccess = nil
            if current.mode == .relay { current.mode = .automatic }
        }
        current.device.urls = Self.routes(via: api, advertised: direct.urls, saved: current.device.urls)
        try DeviceStorage.save(current)
        credentials[id] = current
        if let index = devices.firstIndex(where: { $0.id == id }) { devices[index] = current.device }
        connections[id] = nil
        onlineIDs.remove(id)
        try? await fetch(id, afterWrite: true)
    }

    private func channel(_ id: String) throws -> DeviceConnection {
        guard onlineIDs.contains(id), let connection = connections[id] else { throw AgentError.offline }
        return connection
    }

    func unpair(_ id: String) async throws {
        guard let current = credentials[id] else { throw AgentError.noDevice }
        try lock(id)
        defer { writes.remove(id) }
        do {
            _ = try await channel(id).request("/v1/pair", for: current, method: "DELETE")
        } catch AgentError.rejected(401, _) {
            // The server already revoked the token.
        }
        try removeLocal(id)
    }

    func forget(_ id: String) throws {
        guard !writes.contains(id), credentials[id] != nil else { throw AgentError.noDevice }
        try removeLocal(id)
    }

    private func removeLocal(_ id: String) throws {
        try DeviceStorage.remove(id)
        widgetPins[id] = nil
        UserDefaults.standard.set(widgetPins, forKey: "agentx.widgetPins.v1")
        UserDefaults.standard.removeObject(forKey: updateKey(id))
        AgentAlerts.remove(deviceID: id, tasks: snapshots[id]?.tasks ?? [])
        stopRead(id)
        credentials[id] = nil
        connections[id] = nil
        nextLocalProbe[id] = nil
        devices.removeAll { $0.id == id }
        onlineIDs.remove(id)
        snapshots[id] = nil
        lastSync[id] = nil
        lastPersisted[id] = nil
        errors[id] = nil
        if selectedID == id {
            selectedID = devices.first?.id
            UserDefaults.standard.set(selectedID, forKey: DeviceStorage.selectionKey)
            updateWidget()
        }
        if devices.isEmpty {
            BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: Self.refreshIdentifier)
        }
    }

    func refresh(rescan: Bool = false) async throws {
        guard !demo else { return }
        guard let id = selectedID else { throw AgentError.noDevice }
        if rescan {
            try await change(id, path: "/v1/refresh", body: Data("{}".utf8))
        } else {
            try await fetch(id)
        }
    }

    func save(_ config: Config, projectID: String) async throws {
        let id = try projectDevice(projectID)
        try await change(id, path: "/v1/projects/\(projectID)/config", method: "PUT",
                         body: config.encoded(for: snapshots[id]?.teamVersion))
    }

    func create(goal: String, projectID: String) async throws {
        let id = try projectDevice(projectID)
        try await change(id, path: "/v1/projects/\(projectID)/tasks",
                         body: JSONEncoder().encode(["goal": goal]))
    }

    func decide(_ item: WorkItem, action: String, note: String = "") async throws {
        struct Decision: Encodable { let revision: Int; let action: String; let note: String }
        guard let id = selectedID, snapshot?.tasks.contains(item) == true else { throw AgentError.stale }
        let decision = Decision(revision: item.revision, action: action, note: note)
        try await change(id, path: "/v1/tasks/\(item.id)/decision", body: JSONEncoder().encode(decision))
    }

    func checkUpdate(_ id: String) async throws -> ServiceUpdate {
        guard let current = credentials[id] else { throw AgentError.noDevice }
        let data = try await channel(id).request("/v1/update", for: current)
        guard credentials[id]?.token == current.token,
              let update = try? JSONDecoder().decode(ServiceUpdate.self, from: data)
        else { throw AgentError.invalidResponse }
        return update
    }

    func installUpdate(_ id: String, version: String) async throws {
        try await change(id, path: "/v1/update", body: JSONEncoder().encode(["version": version]))
        // An accepted download isn't proof the new Windows worker started.
        UserDefaults.standard.set(version, forKey: updateKey(id))
    }

    private func updateKey(_ id: String) -> String {
        "agentx.pendingVersion.v1." + id
    }

    private func serviceNotice(_ state: Snapshot) -> String? {
        guard state.protocolVersion == 1 else { return AgentError.incompatible.localizedDescription }
        let key = updateKey(state.deviceId)
        guard let target = UserDefaults.standard.string(forKey: key) else { return nil }
        if state.version.compare(target, options: .numeric) == .orderedAscending {
            return "尚未确认升级至 \(target)，当前运行 \(state.version)。"
        }
        UserDefaults.standard.removeObject(forKey: key)
        return nil
    }

    private func projectDevice(_ project: String) throws -> String {
        guard let id = selectedID, snapshot?.projects.contains(where: { $0.id == project }) == true
        else { throw AgentError.stale }
        return id
    }

    private func lock(_ id: String) throws {
        guard writes.insert(id).inserted else { throw AgentError.message("上次操作仍在进行中。") }
        stopRead(id)
    }

    private func stopRead(_ id: String) {
        polls.removeValue(forKey: id)?.cancel()
        inFlight.removeValue(forKey: id)?.cancel()
        reads[id] = nil
    }

    private func change(_ id: String, path: String, method: String = "POST", body: Data) async throws {
        struct Receipt: Decodable { let ok: Bool }
        guard let current = credentials[id] else { throw AgentError.noDevice }
        guard onlineIDs.contains(id) else { throw AgentError.offline }
        guard snapshots[id]?.protocolVersion == 1 else { throw AgentError.incompatible }
        try lock(id)
        defer { writes.remove(id) }
        do {
            let data = try await channel(id).request(path, for: current, method: method, body: body)
            guard (try? JSONDecoder().decode(Receipt.self, from: data))?.ok == true
            else { throw AgentError.invalidResponse }
        } catch AgentError.rejected(let status, let text) {
            if status == 409 || status == 401 { try? await fetch(id, afterWrite: true) }
            throw AgentError.rejected(status, text)
        } catch {
            onlineIDs.remove(id)
            errors[id] = error.localizedDescription
            throw AgentError.message("未收到操作确认，请同步后核对状态。")
        }
        if path == "/v1/update" {
            onlineIDs.remove(id)
            errors[id] = "服务正在更新，将自动重连。"
        } else {
            // The command was acknowledged. A failed follow-up read must not
            // invite the user to submit the same operation a second time.
            try? await fetch(id, afterWrite: true)
        }
    }

    private func fetch(_ id: String, afterWrite: Bool = false) async throws {
        guard let current = credentials[id], afterWrite || !writes.contains(id) else { return }
        let nonce = UUID()
        reads[id] = nonce
        // A stable WAN session normally avoids probing unrelated LANs. Retry
        // the faster local route periodically and on Wi-Fi/network changes.
        let route = activeRoute(id)
        let retryLocal = route == .relay && current.mode != .relay &&
            (nextLocalProbe[id] ?? .distantPast) <= Date()
        let lastRoute = retryLocal ? nil : route
        inFlight[id]?.cancel()
        let read = Task { try await DeviceConnection.sync(current, active: lastRoute) }
        inFlight[id] = read
        defer {
            if reads[id] == nonce {
                reads[id] = nil
                inFlight[id] = nil
            }
        }
        do {
            let result = try await withTaskCancellationHandler {
                try await read.value
            } onCancel: {
                read.cancel()
            }
            try Task.checkCancellation()
            guard reads[id] == nonce, credentials[id]?.token == current.token else { return }
            let value = result.snapshot
            var old = snapshots[id]
            let now = Date()
            let routes: [String]
            switch result.connection {
            case .local(let api):
                routes = Self.routes(via: api, advertised: value.urls, saved: current.device.urls)
            case .relay:
                // The relay is not a private origin. Retain the last direct
                // route, learning only validated addresses from this PC.
                routes = Self.routes(via: try AgentAPI.preferred(current),
                                     advertised: value.urls, saved: current.device.urls)
            }
            if routes != current.device.urls || current.device.name != value.name {
                var updated = current
                updated.device.name = value.name
                updated.device.urls = routes
                if (try? DeviceStorage.save(updated)) != nil {
                    credentials[id] = updated
                    if let index = devices.firstIndex(where: { $0.id == id }) { devices[index] = updated.device }
                }
            }
            snapshots[id] = value
            lastSync[id] = now
            connections[id] = result.connection
            if result.connection.mode == .relay && lastRoute != .relay {
                nextLocalProbe[id] = now.addingTimeInterval(120)
            }
            onlineIDs.insert(id)
            errors[id] = serviceNotice(value)
            // Avoid rewriting full task history on every idle heartbeat.
            old?.updatedAt = value.updatedAt
            if old != value || now.timeIntervalSince(lastPersisted[id] ?? .distantPast) >= 120 {
                if (try? DeviceStorage.store(.init(snapshot: value, received: now))) != nil {
                    lastPersisted[id] = now
                }
            }
            if id == selectedID { updateWidget() }
            if let old, value.protocolVersion == 1, old.protocolVersion == 1, old.tasks != value.tasks {
                AgentAlerts.compare(old: old, new: value)
            }
        } catch {
            // A newer preference or write can deliberately supersede a poll.
            guard reads[id] == nonce else { return }
            onlineIDs.remove(id)
            if !Task.isCancelled { errors[id] = error.localizedDescription }
            throw error
        }
    }

    // The active route always wins. A verified computer can introduce a VPN
    // address while both devices are still on Wi-Fi, never a new identity.
    nonisolated static func routes(via api: AgentAPI, advertised: [String]?, saved: [String]) -> [String] {
        var urls = [api.baseURL]
        for candidate in (advertised ?? []) + saved {
            if urls.count == 12 { break }
            guard let route = try? AgentAPI(baseURL: candidate, fingerprint: api.fingerprint),
                  !urls.contains(route.baseURL) else { continue }
            urls.append(route.baseURL)
        }
        return urls
    }

    nonisolated static func decodeSnapshot(_ data: Data, expectedID: String) throws -> Snapshot {
        struct Header: Decodable {
            let deviceId: String
            let name: String
            let version: String
            let protocolVersion: Int
            let updatedAt: Int
        }
        guard let info = try? JSONDecoder().decode(Header.self, from: data)
        else { throw AgentError.invalidResponse }
        guard info.deviceId == expectedID else { throw AgentError.identity }
        guard info.protocolVersion == 1 else {
            return Snapshot(deviceId: info.deviceId, name: info.name, version: info.version,
                            protocolVersion: info.protocolVersion, updatedAt: info.updatedAt,
                            harnesses: [], projects: [], tasks: [], usage: [])
        }
        guard let value = try? JSONDecoder().decode(Snapshot.self, from: data)
        else { throw AgentError.invalidResponse }
        return value
    }
}
