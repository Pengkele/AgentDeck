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
    @Published private(set) var relayChecks: [String: RelayCheck] = [:]
    @Published private(set) var siteChecks: [String: RelayCheck] = [:]
    @Published private(set) var streamChecks: [String: RelayCheck] = [:]
    @Published private(set) var checkingRelay: Set<String> = []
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
    private var route = NetworkRoute()
    private var path: DeviceNetwork { route.network }
    private var pathRevision: UUID { route.revision }
    @Published private var recoveryTimers: [String: Task<Void, Never>] = [:]
    private var recheckAfterWrite: Set<String> = []
    private var maintenance: [String: Task<Void, Never>] = [:]
    private var repairAfter: [String: Date] = [:]
    private var nextLocalProbe: [String: Date] = [:]
    private var lastPersisted: [String: Date] = [:]
    private let demo: Bool
    private var unlocked = false

    var snapshot: Snapshot? { selectedID.flatMap { snapshots[$0] } }
    var device: PairedDevice? { devices.first { $0.id == selectedID } }
    var lastUpdated: Date? { selectedID.flatMap { lastSync[$0] } }
    var lastError: String? { errors[selectedID ?? ""] }
    var isOnline: Bool { selectedID.map { onlineIDs.contains($0) } ?? false }
    var isReconnecting: Bool { selectedID.map { reconnecting($0) } ?? false }
    func reconnecting(_ id: String) -> Bool {
        foreground != nil && !onlineIDs.contains(id) && recoveryTimers[id] != nil
    }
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
    func relayOptedOut(_ id: String) -> Bool { credentials[id]?.relayOptOut == true }

    func activeRoute(_ id: String) -> ConnectionMode? {
        guard onlineIDs.contains(id) else { return nil }
        return connections[id]?.mode ?? (demo ? .local : nil)
    }

    func hasRelay(_ id: String) -> Bool {
        if demo { return snapshots[id]?.remote?.enabled == true }
        return credentials[id]?.hasRelay == true
    }

    func streamEnabled(_ id: String) -> Bool {
        if demo { return snapshots[id]?.remote?.streamEnabled == true }
        return credentials[id]?.streamEnabled == true && !relayOptedOut(id)
    }

    func streaming(_ id: String) -> Bool {
        onlineIDs.contains(id) && connections[id]?.isStream == true
    }

    func recordSiteFailure(_ error: Error, for id: String) {
        guard !Task.isCancelled, credentials[id] != nil, let issue = error as? AgentError else { return }
        switch issue {
        case .network, .relayAuthorization: recordCheck(.failure(issue), for: id, force: true)
        default: break
        }
    }

    // A site-level authorization test does not prove that the PC replied.
    // Never reuse it as a successful end-to-end check.
    func checkSiteAccess(_ id: String) async throws -> Bool {
        guard let entry = credentials[id], entry.hasRelay, let access = entry.relayAccess else { return false }
        let revision = pathRevision
        try await RemoteRelay.checkAccess(access)
        try Task.checkCancellation()
        guard revision == pathRevision else { throw AgentError.network(.interrupted) }
        guard credentials[id]?.token == entry.token, credentials[id]?.relayAccess == access else {
            throw AgentError.stale
        }
        return true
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
                relayChecks[id] = DeviceStorage.relayCheck(id)
                siteChecks[id] = relayChecks[id]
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
            if value.remote?.enabled == true && value.remote?.status == "online" {
                relayChecks[id] = RelayCheck(checkedAt: Date(), success: true, message: "iPhone 已经由中继同步。")
            }
        }
        selectedID = devices.first?.id
    }

    static func preview(_ snapshots: [Snapshot]) -> AgentStore {
        AgentStore(fixtures: snapshots)
    }
    #endif

    func start() {
        guard !demo, foreground == nil else { return }
        resetRoute(to: .unknown)
        let monitor = NWPathMonitor()
        network = monitor
        monitor.pathUpdateHandler = { [weak self, weak monitor] path in
            Task { @MainActor in
                guard let self, let monitor, self.network === monitor else { return }
                self.resetRoute(to: DeviceNetwork(path))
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

    // A previously confirmed PC can be reconnecting with a readable cache,
    // but must not accept another write until a fresh response is verified.
    // The deadline also covers a stalled retry and is never extended by polls.
    private func beginRecovery(_ id: String) {
        onlineIDs.remove(id)
        guard foreground != nil, recoveryTimers[id] == nil, path != .cellularDenied else { return }
        let grace: Duration = path == .disconnected ? .seconds(4) : .seconds(38)
        recoveryTimers[id] = Task { [weak self] in
            do { try await Task.sleep(for: grace) } catch { return }
            guard let self, !Task.isCancelled else { return }
            self.recoveryTimers[id] = nil
            self.errors[id] = (self.path.failure ?? AgentError.offline).localizedDescription
        }
    }

    private func endRecovery(_ id: String) {
        recoveryTimers.removeValue(forKey: id)?.cancel()
    }

    private func resetRoute(to next: DeviceNetwork) {
        let prior = path
        guard route.move(to: next) else {
            // A switch between two Wi-Fi networks can retain the same interface
            // type. Reconsider LAN on the next heartbeat without tearing down
            // a good relay or cancelling a slow encrypted response.
            if next == .local { nextLocalProbe.removeAll() }
            return
        }
        nextLocalProbe.removeAll()
        connections.removeAll()
        for device in devices {
            let id = device.id
            stopRead(id)
            if writes.contains(id) { recheckAfterWrite.insert(id) }
            if next.failure != nil || next == .unknown || prior == .disconnected { endRecovery(id) }
            beginRecovery(id)
            errors[id] = next.failure?.localizedDescription
        }
        pollDevices()
    }

    // Each machine has at most one heartbeat in flight. An unreachable laptop
    // must not delay approval and completion alerts from another computer.
    private func pollDevices() {
        guard path != .unknown, path.failure == nil, foreground != nil else { return }
        for device in devices {
            let id = device.id
            guard reads[id] == nil, polls[id] == nil, !writes.contains(id) else { continue }
            // Storage may have finished restoring after the initial path event.
            if !onlineIDs.contains(id), errors[id] == nil { beginRecovery(id) }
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
        network?.cancel()
        network = nil
        resetRoute(to: .unknown)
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
        if RoamingSetup.deviceID(in: text) != nil {
            try await importRoaming(text)
            return
        }
        await restore()
        guard !demo, unlocked else { throw AgentError.credentials }
        let code = try PairingCode.parse(text)
        let id = code.deviceId
        if let current = credentials[id], current.device.fingerprint != code.fingerprint {
            throw AgentError.identity
        }
        try lock(id)
        defer { unlock(id) }
        let api = try await AgentAPI.reachable(urls: code.urls, pin: code.fingerprint)
        let body = try JSONEncoder().encode(["code": code.code, "clientName": "iPhone"])
        let data = try await api.request("/v1/pair", method: "POST", body: body)
        guard let result = try? JSONDecoder().decode(Result.self, from: data),
              result.deviceId == id, !result.token.isEmpty else { throw AgentError.identity }
        let phone = PairedDevice(id: id, name: code.name,
                                 urls: [api.baseURL] + code.urls.filter { $0 != api.baseURL },
                                 fingerprint: code.fingerprint)
        let prior = credentials[id]
        let saved = DeviceCredential(device: phone, token: result.token,
                                     mode: prior?.mode == .local ? .local : .automatic,
                                     relayOptOut: prior?.relayOptOut)
        do {
            try DeviceStorage.save(saved)
        } catch {
            // Do not leave an orphaned authorization if Keychain rejected the write.
            _ = try? await api.request("/v1/pair", method: "DELETE", token: saved.token)
            throw error
        }
        credentials[id] = saved
        connections[id] = nil
        clearCheck(id)
        devices.removeAll { $0.id == id }
        devices.append(phone)
        selectedID = id
        UserDefaults.standard.set(id, forKey: DeviceStorage.selectionKey)
        onlineIDs.remove(id)
        try? await fetch(id, afterWrite: true)
        Task { await AgentAlerts.askPermission() }
    }

    // This QR updates only an existing pairing. An unsuccessful probe leaves
    // both the previous Keychain record and its working LAN route untouched.
    func importRoaming(_ text: String) async throws {
        await restore()
        guard !demo, unlocked else { throw AgentError.credentials }
        guard let id = RoamingSetup.deviceID(in: text) else { throw AgentError.invalidCode }
        guard let old = credentials[id] else { throw AgentError.message("请先与这台电脑配对。") }
        var candidate = try RoamingSetup.open(text, for: old)
        guard candidate.device == old.device, candidate.token == old.token, candidate.hasRelay else {
            throw AgentError.identity
        }
        // Scanning a roaming code explicitly enables remote operation.
        candidate.mode = .automatic
        candidate.relayOptOut = false
        try beginCheck(id)
        defer { checkingRelay.remove(id) }
        let result = try await probe(candidate, importing: true, only: .site)
        guard credentials[id]?.token == old.token, credentials[id]?.mode == old.mode,
              credentials[id]?.relayAccess == old.relayAccess, !writes.contains(id) else { throw AgentError.stale }
        try DeviceStorage.save(candidate)
        stopRead(id)
        credentials[id] = candidate
        repairAfter[id] = nil
        try accept(result, for: candidate)
        select(id)
    }

    private func beginCheck(_ id: String) throws {
        guard !writes.contains(id), checkingRelay.insert(id).inserted else {
            throw AgentError.message("正在检查此电脑的连接，请稍后再试。")
        }
    }

    private func clearCheck(_ id: String) {
        relayChecks[id] = nil
        siteChecks[id] = nil
        streamChecks[id] = nil
        repairAfter[id] = nil
        DeviceStorage.saveCheck(nil, for: id)
    }

    // The combined test failed on every eligible transport. Don't let a
    // stale positive or a credential error on one path stand for the other.
    private func externalFailure(_ error: Error, for id: String) {
        guard streamEnabled(id) else {
            recordCheck(.failure(error), for: id, force: true)
            return
        }
        if siteChecks[id]?.success == true {
            siteChecks[id] = nil
            relayChecks[id] = nil
            DeviceStorage.saveCheck(nil, for: id)
        }
        if let issue = error as? AgentError, issue.isRelayAuthorizationError, hasRelay(id) {
            recordCheck(.failure(issue), for: id, force: true)
            streamChecks[id] = .failure(AgentError.network(.streamUnavailable))
            return
        }
        streamChecks[id] = .failure(error)
    }

    private func recordCheck(_ check: RelayCheck, for id: String, force: Bool = false) {
        if !force, let old = relayChecks[id], old.message == check.message,
           old.success == check.success, check.checkedAt.timeIntervalSince(old.checkedAt) < 60 { return }
        relayChecks[id] = check
        siteChecks[id] = check
        DeviceStorage.saveCheck(check, for: id)
    }

    private func verified(_ id: String, stream: Bool = false, force: Bool = false) {
        if stream {
            streamChecks[id] = RelayCheck(checkedAt: Date(), success: true, message: "已通过备用加密中继收到电脑回复。")
            return
        }
        recordCheck(RelayCheck(checkedAt: Date(), success: true, message: "iPhone 已经由中继同步。"),
                    for: id, force: force)
    }

    private func probe(
        _ entry: DeviceCredential, importing: Bool = false, only: DeviceConnection.Path? = nil
    ) async throws -> DeviceConnection.Reading {
        let id = entry.device.id
        let revision = pathRevision
        do {
            let result = try await DeviceConnection.verifiedRelay(entry, only: only)
            try Task.checkCancellation()
            guard credentials[id]?.token == entry.token else { throw AgentError.stale }
            guard revision == pathRevision else { throw AgentError.network(.interrupted) }
            if !importing { verified(id, stream: result.connection.isStream, force: true) }
            return result
        } catch {
            if !importing, revision == pathRevision, credentials[id]?.token == entry.token,
               !Task.isCancelled {
                if only == nil {
                    externalFailure(error, for: id)
                } else if only == .stream {
                    streamChecks[id] = .failure(error)
                } else {
                    recordCheck(.failure(error), for: id, force: true)
                }
            }
            throw error
        }
    }

    func testRelay(_ id: String) async throws {
        try await testRemote(id, only: nil)
    }

    func testSiteRelay(_ id: String) async throws {
        try await testRemote(id, only: .site)
    }

    func testStream(_ id: String) async throws {
        try await testRemote(id, only: .stream)
    }

    /// An authenticated direct PUT can start a listener for this pairing.
    /// Away from the LAN we can only test an already provisioned listener.
    func setStream(_ enabled: Bool, for id: String) async throws {
        struct Receipt: Decodable { let enabled: Bool }
        guard var current = credentials[id], !demo else { throw AgentError.noDevice }
        if enabled && current.relayOptOut == true {
            throw AgentError.message("已关闭远程连接，请先重新开启外网。")
        }
        try beginCheck(id)
        defer { checkingRelay.remove(id) }
        let revision = pathRevision
        try lock(id)
        defer { unlock(id) }
        let local: AgentAPI?
        if case .local(let api) = connections[id], onlineIDs.contains(id) {
            local = api
        } else {
            local = nil
        }
        if !enabled {
            // Withdraw consent on this phone first, even if the PC is offline.
            current.streamEnabled = false
            current.pendingStreamOff = true
            if current.mode == .relay && !current.hasRelay { current.mode = .automatic }
            try DeviceStorage.save(current)
            credentials[id] = current
            streamChecks[id] = nil
            if connections[id]?.isStream == true {
                onlineIDs.remove(id)
                connections[id] = nil
                recheckAfterWrite.insert(id)
            }
        }
        if let api = local {
            guard api.fingerprint == current.device.fingerprint else { throw AgentError.identity }
            guard snapshots[id]?.remote?.streamEnabled != nil else {
                if !enabled { return }
                throw AgentError.message("请先把 Windows 服务升级到 2.1.3 或更高版本。")
            }
            let response = try await api.request("/v1/stream", method: "PUT", token: current.token,
                                                 body: JSONEncoder().encode(["enabled": enabled]))
            guard try JSONDecoder().decode(Receipt.self, from: response).enabled == enabled else {
                throw AgentError.invalidResponse
            }
            guard credentials[id]?.token == current.token else { throw AgentError.stale }
            snapshots[id]?.remote?.streamEnabled = enabled
            snapshots[id]?.remote?.streamStatus = enabled ? "waiting" : "disabled"
        } else if !enabled {
            return
        }
        current.streamEnabled = enabled
        current.pendingStreamOff = nil
        if enabled && current.mode == .local { current.mode = .automatic }
        // Off-LAN don't commit a new choice until a matching computer replies.
        if local != nil {
            try DeviceStorage.save(current)
            credentials[id] = current
        }
        guard enabled else { return }
        guard revision == pathRevision else { throw AgentError.network(.interrupted) }
        let result = try await probe(current, only: .stream)
        guard credentials[id]?.token == current.token, pathRevision == revision else { throw AgentError.stale }
        if local == nil {
            try DeviceStorage.save(current)
            credentials[id] = current
            try accept(result, for: current)
        } else {
            snapshots[id]?.remote = result.snapshot.remote
        }
    }

    private func testRemote(_ id: String, only: DeviceConnection.Path?) async throws {
        guard let current = credentials[id] else { throw AgentError.noDevice }
        try beginCheck(id)
        defer { checkingRelay.remove(id) }
        let result = try await probe(current, only: only)
        if activeRoute(id) == .local {
            snapshots[id]?.remote = result.snapshot.remote
        } else if current.mode != .local, credentials[id] == current,
           !writes.contains(id) {
            stopRead(id)
            try accept(result, for: current)
        }
    }

    // The preference is a local choice. Even an unreachable service must not
    // prevent switching back from relay-only to direct or automatic.
    func setConnectionMode(_ mode: ConnectionMode, for id: String) async throws {
        guard var current = credentials[id] else { throw AgentError.noDevice }
        guard !writes.contains(id) else { throw AgentError.message("上次操作仍在进行中。") }
        guard mode != .relay || current.hasRemoteRoute else {
            throw DeviceConnection.missingRelay
        }
        // Do not persist relay-only until this specific phone has fetched
        // and authenticated a real snapshot without a LAN fallback.
        if mode == .relay {
            try beginCheck(id)
            defer { checkingRelay.remove(id) }
            let result = try await probe(current)
            guard var latest = credentials[id], latest.token == current.token,
                  latest.relayAccess == current.relayAccess, latest.mode == current.mode,
                  !writes.contains(id) else { throw AgentError.stale }
            latest.mode = .relay
            latest.relayOptOut = false
            try DeviceStorage.save(latest)
            stopRead(id)
            credentials[id] = latest
            try accept(result, for: latest)
            return
        }
        current.mode = mode
        try DeviceStorage.save(current)
        credentials[id] = current
        if mode == .local { maintenance[id]?.cancel() }
        stopRead(id)
        connections[id] = nil
        onlineIDs.remove(id)
        errors[id] = nil
        try await fetch(id)
    }

    func configureRelay(_ access: String, for id: String) async throws {
        try await configureRelay(access, for: id, automatic: false)
    }

    private func configureRelay(_ access: String, for id: String, automatic: Bool) async throws {
        try beginCheck(id)
        defer { checkingRelay.remove(id) }
        let current: DeviceCredential
        do {
            guard let saved = try await provision(access, for: id, automatic: automatic) else { return }
            current = saved
        } catch {
            if !access.isEmpty && !Task.isCancelled && credentials[id] != nil {
                recordCheck(.failure(error), for: id, force: true)
            }
            throw error
        }
        guard current.hasRelay else {
            clearCheck(id)
            try? await fetch(id)
            return
        }
        // This read cannot silently succeed over the LAN. A failed check
        // reports separately and never removes a good direct connection.
        let result = try await probe(current, only: .site)
        guard credentials[id]?.relayAccess == current.relayAccess, !writes.contains(id) else { return }
        if activeRoute(id) == .local {
            snapshots[id]?.remote = result.snapshot.remote
        } else if current.mode != .local {
            stopRead(id)
            try accept(result, for: current)
        }
    }

    private func provision(_ access: String, for id: String, automatic: Bool) async throws -> DeviceCredential? {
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
        defer { unlock(id) }
        // Provisioning is always a pinned direct transaction.
        // Resolve the route before the single PUT, even when relay-only is set.
        let revision = pathRevision
        let (api, data) = try await AgentAPI.localState(current, connected: activeRoute(id) == .local)
        let direct = try Self.decodeSnapshot(data, expectedID: id)
        guard revision == pathRevision else { throw AgentError.network(.interrupted) }
        guard direct.protocolVersion == 1, direct.remote != nil else {
            throw AgentError.message("请先升级 Windows 服务，再设置中继。")
        }
        if automatic {
            guard code == "automatic",
                  current.maintenance(remote: direct.remote, check: relayChecks[id], now: Date()) == .provision
            else { return nil }
        }
        try Task.checkCancellation()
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
            current.streamEnabled = false
            current.pendingStreamOff = nil
            if current.mode == .relay { current.mode = .automatic }
        }
        current.relayVersion = nil
        current.relayOptOut = !receipt.enabled
        current.device.urls = Self.routes(via: api, advertised: direct.urls, saved: current.device.urls)
        try DeviceStorage.save(current)
        credentials[id] = current
        if let index = devices.firstIndex(where: { $0.id == id }) { devices[index] = current.device }
        if activeRoute(id) == .relay {
            connections[id] = nil
            onlineIDs.remove(id)
        }
        return current
    }

    private func channel(_ id: String) throws -> DeviceConnection {
        guard onlineIDs.contains(id), let connection = connections[id] else { throw AgentError.offline }
        return connection
    }

    func unpair(_ id: String) async throws {
        guard let current = credentials[id] else { throw AgentError.noDevice }
        try lock(id)
        defer { unlock(id) }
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
        clearCheck(id)
        maintenance[id]?.cancel()
        widgetPins[id] = nil
        UserDefaults.standard.set(widgetPins, forKey: "agentx.widgetPins.v1")
        UserDefaults.standard.removeObject(forKey: updateKey(id))
        AgentAlerts.remove(deviceID: id, tasks: snapshots[id]?.tasks ?? [])
        stopRead(id)
        endRecovery(id)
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
                         body: config.encoded(for: snapshots[id]?.teamVersion, gitVersion: snapshots[id]?.gitVersion))
    }

    func create(goal: String, projectID: String) async throws {
        let id = try projectDevice(projectID)
        try await change(id, path: "/v1/projects/\(projectID)/tasks",
                         body: JSONEncoder().encode(["goal": goal]))
    }

    // Team details are read only while requested by a task view. This read
    // never locks approvals, cancels a state poll or changes the active route.
    func loadTeam(for item: WorkItem) async throws -> TaskTeam {
        try Task.checkCancellation()
        guard let id = selectedID, let current = credentials[id], let state = snapshots[id] else {
            throw AgentError.noDevice
        }
        let source = try channel(id)
        let revision = pathRevision
        let team = try await TaskTeam.read(for: item, in: state, deviceID: id) { path in
            try await source.request(path, for: current, method: "GET")
        }
        try Task.checkCancellation()
        guard selectedID == id, pathRevision == revision, activeRoute(id) == source.mode,
              let latest = credentials[id], latest.token == current.token,
              latest.device.fingerprint == current.device.fingerprint,
              latest.mode == current.mode, latest.relayVersion == current.relayVersion,
              latest.relayAccess == current.relayAccess, let updated = snapshots[id] else {
            throw AgentError.stale
        }
        try TaskTeam.validate(item, in: updated, deviceID: id)
        return team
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

    private func unlock(_ id: String) {
        writes.remove(id)
        if recheckAfterWrite.remove(id) != nil {
            pollDevices()
        } else {
            scheduleMaintenance(id)
        }
    }

    // Trigger only from the verified direct state of this same computer.
    // Do not bootstrap from a restored cache, background fetch, or another
    // device's credential. Back off after failure instead of looping PUTs.
    private func scheduleMaintenance(_ id: String) {
        let now = Date()
        guard foreground != nil, activeRoute(id) == .local,
              maintenance[id] == nil, !checkingRelay.contains(id), !writes.contains(id),
              (repairAfter[id] ?? .distantPast) <= now,
              let current = credentials[id], let value = snapshots[id], value.protocolVersion == 1
        else { return }
        let action = current.maintenance(remote: value.remote, check: siteChecks[id], now: now)
        let disableStream = current.pendingStreamOff == true && value.remote?.streamEnabled == true
        let verifyStream = current.streamEnabled == true && current.mode != .local &&
            value.remote?.streamEnabled == true && streamChecks[id] == nil
        guard disableStream || verifyStream || action != nil else { return }
        let revision = pathRevision
        maintenance[id] = Task { [weak self] in
            guard let self else { return }
            defer { self.maintenance[id] = nil }
            guard !Task.isCancelled, self.pathRevision == revision,
                  self.activeRoute(id) == .local, self.credentials[id] == current,
                  !self.writes.contains(id), !self.checkingRelay.contains(id) else { return }
            if disableStream {
                self.repairAfter[id] = Date().addingTimeInterval(120)
                try? await self.setStream(false, for: id)
                return
            }
            if verifyStream {
                try? await self.testStream(id)
                return
            }
            if action == .verify {
                do { try await self.testSiteRelay(id); return }
                catch AgentError.relayAuthorization {
                    guard value.remote?.provisioned == true else { return }
                } catch { return }
            }
            guard !Task.isCancelled, self.pathRevision == revision,
                  self.activeRoute(id) == .local, self.credentials[id]?.token == current.token else { return }
            self.repairAfter[id] = Date().addingTimeInterval(120)
            try? await self.configureRelay("automatic", for: id, automatic: true)
        }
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
        defer { unlock(id) }
        do {
            let data = try await channel(id).request(path, for: current, method: method, body: body)
            guard (try? JSONDecoder().decode(Receipt.self, from: data))?.ok == true
            else { throw AgentError.invalidResponse }
        } catch AgentError.rejected(let status, let text) {
            if status == 401 {
                onlineIDs.remove(id)
                endRecovery(id)
                errors[id] = AgentError.rejected(status, text).localizedDescription
            } else if status == 409 { try? await fetch(id, afterWrite: true) }
            throw AgentError.rejected(status, text)
        } catch {
            // Resolve an uncertain outcome with a GET after unlocking. Never
            // send the write again, even if another transport becomes available.
            beginRecovery(id)
            recheckAfterWrite.insert(id)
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
        // A pull-to-refresh can coincide with a heartbeat. Join its state GET
        // rather than cancelling the upload and competing for the same inbox.
        if let read = inFlight[id] {
            _ = try await read.value
            return
        }
        let nonce = UUID()
        reads[id] = nonce
        // A stable WAN session normally avoids probing unrelated LANs. Retry
        // the faster local route periodically and on Wi-Fi/network changes.
        let route = activeRoute(id)
        let retryLocal = route == .relay && current.mode != .relay &&
            (nextLocalProbe[id] ?? .distantPast) <= Date()
        let lastRoute = retryLocal ? nil : route
        let networkPath = path
        let preferStream = lastRoute == .relay ? connections[id]?.isStream == true : true
        let read = Task { [weak self] in
            try await DeviceConnection.pollState(current, active: lastRoute, network: networkPath,
                                                 preferStream: preferStream) { [weak self] delay in
                guard let self, self.foreground != nil, self.reads[id] == nonce,
                      self.onlineIDs.contains(id) || self.reconnecting(id) else { return false }
                self.beginRecovery(id)
                try await Task.sleep(for: delay)
                return self.reads[id] == nonce && self.reconnecting(id)
            }
        }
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
            guard reads[id] == nonce, credentials[id] == current else { return }
            try accept(result, for: current)
            if result.connection.mode == .relay && lastRoute != .relay {
                nextLocalProbe[id] = Date().addingTimeInterval(120)
            }
        } catch {
            // A newer preference or write can deliberately supersede a poll.
            guard reads[id] == nonce, credentials[id] == current else { return }
            if !Task.isCancelled, !(error is CancellationError) {
                onlineIDs.remove(id)
                endRecovery(id)
                errors[id] = error.localizedDescription
                if current.hasRemoteRoute && current.mode != .local,
                   let issue = error as? AgentError {
                    switch issue {
                    case .rejected, .network(.localRoute): break
                    default: externalFailure(issue, for: id)
                    }
                }
            }
            throw error
        }
    }

    private func accept(_ result: DeviceConnection.Reading, for current: DeviceCredential) throws {
        let value = result.snapshot
        let id = current.device.id
        guard value.deviceId == id, credentials[id]?.token == current.token else { throw AgentError.identity }
        var old = snapshots[id]
        let now = Date()
        var updated = current
        updated.device.name = value.name
        switch result.connection {
        case .local(let api):
            updated.device.urls = Self.routes(via: api, advertised: value.urls, saved: current.device.urls)
            if let issue = result.relayIssue { externalFailure(issue, for: id) }
            if value.remote?.autoDisabled == true && value.remote?.enabled == false {
                updated.relayAccess = nil
                updated.relayVersion = nil
                updated.relayOptOut = true
                updated.streamEnabled = false
                updated.pendingStreamOff = nil
                clearCheck(id)
            } else if let allowed = value.remote?.streamEnabled {
                if allowed && current.canImportStreamConsent {
                    // A fresh pinned LAN state can confirm a later PC opt-in.
                    updated.streamEnabled = true
                } else if !allowed {
                    updated.pendingStreamOff = nil
                    if updated.streamEnabled == true { updated.streamEnabled = nil }
                    streamChecks[id] = nil
                }
            }
        case .relay, .stream:
            if let preferred = try? AgentAPI.preferred(current) {
                updated.device.urls = Self.routes(via: preferred, advertised: value.urls, saved: current.device.urls)
            }
            if value.protocolVersion == 1 { verified(id, stream: result.connection.isStream) }
            if activeRoute(id) != .relay {
                nextLocalProbe[id] = now.addingTimeInterval(120)
            }
        }
        if updated != current, (try? DeviceStorage.save(updated)) != nil {
            credentials[id] = updated
            if let index = devices.firstIndex(where: { $0.id == id }) { devices[index] = updated.device }
        }
        snapshots[id] = value
        lastSync[id] = now
        connections[id] = result.connection
        onlineIDs.insert(id)
        endRecovery(id)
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
        scheduleMaintenance(id)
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
