import Foundation
import Security

struct DeviceCredential: Codable, Hashable, Sendable {
    var device: PairedDevice
    let token: String
    // Only the Keychain contains these values. Older records decode as
    // automatic mode with direct connections until a relay is configured.
    var relayAccess: String? = nil
    var mode: ConnectionMode? = nil
    var relayOptOut: Bool? = nil
    var relayVersion: Int? = nil
    // nil is a legacy pairing. A pinned direct read or a signed opt-in for
    // this exact pairing can import the Windows owner's explicit permission.
    var streamEnabled: Bool? = nil
    var pendingStreamOff: Bool? = nil
    // Keep this after a subsequent direct sync clears streamEnabled. An
    // installed proof must not enable the same channel again on next launch.
    var streamConsentIssuedAt: UInt64? = nil

    var canImportStreamConsent: Bool {
        streamEnabled == nil && pendingStreamOff != true && relayOptOut != true && mode != .local
    }

    var hasRelay: Bool {
        guard let access = relayAccess, access != token else { return false }
        return DeviceConnection.validAccess(access)
    }

    var hasRemoteRoute: Bool {
        relayOptOut != true && (hasRelay || streamEnabled == true)
    }

    enum Maintenance: Equatable { case provision, verify }

    // A missing opt-out flag is an upgrade from a version that did not
    // distinguish "never configured" from "owner explicitly disabled".
    func maintenance(remote: RemoteState?, check: RelayCheck?, now: Date) -> Maintenance? {
        guard (mode ?? .automatic) == .automatic, relayOptOut != true,
              let remote, remote.autoDisabled != true else { return nil }
        let wrongVersion = (remote.transportVersion ?? 1) != (relayVersion ?? 1)
        if remote.provisioned == true &&
            (!remote.enabled || !hasRelay || wrongVersion || check?.needsAccess == true) {
            return .provision
        }
        guard remote.enabled, hasRelay else { return nil }
        guard let check else { return .verify }
        let age = now.timeIntervalSince(check.checkedAt)
        return age < 0 || age >= (check.success ? 21_600 : 120) ? .verify : nil
    }
}

struct RelayCheck: Codable, Hashable, Sendable {
    let checkedAt: Date
    let success: Bool
    let message: String
    var needsAccess: Bool = false

    static func failure(_ error: Error, at date: Date = Date()) -> RelayCheck {
        let issue = error as? AgentError ?? .offline
        let message: String
        switch issue {
        case .network, .relayAuthorization, .relayNoReply, .identity, .credentials, .incompatible:
            message = issue.localizedDescription
        case .rejected(401, _): message = "电脑已撤销手机授权，请重新配对。"
        default: message = "未能通过中继获取电脑状态，请稍后重新测试。"
        }
        return RelayCheck(checkedAt: date, success: false, message: message,
                          needsAccess: issue.isRelayAuthorizationError)
    }
}

enum DeviceStorage {
    static let selectionKey = "agentx.deviceID.v1"

    // Only timestamps and fixed, sanitized status strings may leave Keychain.
    static func relayCheck(_ id: String) -> RelayCheck? {
        guard let data = UserDefaults.standard.data(forKey: "agentx.relayCheck.v1." + id) else { return nil }
        return try? JSONDecoder().decode(RelayCheck.self, from: data)
    }

    static func saveCheck(_ check: RelayCheck?, for id: String) {
        let key = "agentx.relayCheck.v1." + id
        guard let check else { UserDefaults.standard.removeObject(forKey: key); return }
        UserDefaults.standard.set(try? JSONEncoder().encode(check), forKey: key)
    }

    private static func query(_ id: String? = nil) -> [String: Any] {
        var request: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "com.pengkele.agentx.v1.devices",
            kSecAttrSynchronizable as String: false
        ]
        if let id { request[kSecAttrAccount as String] = id }
        return request
    }

    static func credentials() throws -> [DeviceCredential] {
        var request = query()
        request[kSecMatchLimit as String] = kSecMatchLimitAll
        request[kSecReturnAttributes as String] = true
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        guard status != errSecItemNotFound else { return [] }
        guard status == errSecSuccess, let records = result as? [[String: Any]] else {
            throw AgentError.credentials
        }
        return try records.map { record in
            // Password queries can only retrieve one secret at a time.
            guard let account = record[kSecAttrAccount as String] as? String,
                  UUID(uuidString: account) != nil else { throw AgentError.credentials }
            return try credential(for: account)
        }.sorted { $0.device.name.localizedStandardCompare($1.device.name) == .orderedAscending }
    }

    private static func credential(for account: String) throws -> DeviceCredential {
        var lookup = query(account)
        lookup[kSecMatchLimit as String] = kSecMatchLimitOne
        lookup[kSecReturnData as String] = true
        var value: CFTypeRef?
        guard SecItemCopyMatching(lookup as CFDictionary, &value) == errSecSuccess,
              let data = value as? Data,
              let credential = try? JSONDecoder().decode(DeviceCredential.self, from: data),
              credential.device.id == account else { throw AgentError.credentials }
        return credential
    }

    // Keep blocking reads off the UI executor and serialize simultaneous
    // app launch and background restores through the same migration.
    private actor Restorer {
        func load() throws -> [(DeviceCredential, Cache?)] {
            let consent = StreamConsent.bundled()
            return try DeviceStorage.credentials().map { stored in
                (DeviceStorage.importing(consent, for: stored), DeviceStorage.cached(stored.device.id))
            }
        }
    }
    private static let restorer = Restorer()

    static func restore() async throws -> [(DeviceCredential, Cache?)] {
        try await restorer.load()
    }

    static func save(_ credential: DeviceCredential) throws {
        try write(credential, allowInsert: true)
    }

    // Update only the pairing we just restored. Never recreate a missing
    // Keychain item or enable a route in memory when persistence failed.
    static func importing(_ consent: StreamConsent?, for stored: DeviceCredential) -> DeviceCredential {
        guard let updated = consent?.applying(to: stored) else { return stored }
        do {
            let latest = try credential(for: stored.device.id)
            guard latest == stored else { return latest }
            try write(updated, allowInsert: false)
            return updated
        } catch {
            return stored
        }
    }

    private static func write(_ credential: DeviceCredential, allowInsert: Bool) throws {
        let request = query(credential.device.id)
        let attributes: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(credential),
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        ]
        var status = SecItemUpdate(request as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound && allowInsert {
            let record = request.merging(attributes) { _, new in new }
            status = SecItemAdd(record as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw AgentError.credentials }
    }

    static func remove(_ id: String) throws {
        let status = SecItemDelete(query(id) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw AgentError.credentials
        }
        if let file = try? cacheURL(id) {
            try? FileManager.default.removeItem(at: file)
        }
    }

    // The phone's last successful fetch time is independent of the PC clock.
    struct Cache: Codable, Sendable {
        let snapshot: Snapshot
        let received: Date
    }

    private static func cacheURL(_ id: String) throws -> URL {
        guard UUID(uuidString: id) != nil else { throw AgentError.identity }
        var directory = URL.applicationSupportDirectory.appending(path: "AgentX-v1", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var settings = URLResourceValues()
        settings.isExcludedFromBackup = true
        try directory.setResourceValues(settings)
        return directory.appendingPathComponent(id + ".json")
    }

    static func cached(_ id: String) -> Cache? {
        guard let url = try? cacheURL(id), let data = try? Data(contentsOf: url),
              let value = try? JSONDecoder().decode(Cache.self, from: data),
              value.snapshot.deviceId == id else { return nil }
        return value
    }

    static func store(_ cache: Cache) throws {
        let data = try JSONEncoder().encode(cache)
        try data.write(to: cacheURL(cache.snapshot.deviceId),
                       options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }
}
