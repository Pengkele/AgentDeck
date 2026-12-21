import Foundation
import Security

struct DeviceCredential: Codable, Hashable, Sendable {
    var device: PairedDevice
    let token: String
    // Only the Keychain contains these values. Older records decode as
    // automatic mode with direct connections until a relay is configured.
    var relayAccess: String? = nil
    var mode: ConnectionMode? = nil
}

enum DeviceStorage {
    static let selectionKey = "agentx.deviceID.v1"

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
            var lookup = query(account)
            lookup[kSecMatchLimit as String] = kSecMatchLimitOne
            lookup[kSecReturnData as String] = true
            var value: CFTypeRef?
            guard SecItemCopyMatching(lookup as CFDictionary, &value) == errSecSuccess,
                  let data = value as? Data,
                  let credential = try? JSONDecoder().decode(DeviceCredential.self, from: data),
                  credential.device.id == account else { throw AgentError.credentials }
            return credential
        }.sorted { $0.device.name.localizedStandardCompare($1.device.name) == .orderedAscending }
    }

    // Keychain and cached state reads may block; keep them off the UI executor.
    static func restore() async throws -> [(DeviceCredential, Cache?)] {
        try credentials().map { ($0, cached($0.device.id)) }
    }

    static func save(_ credential: DeviceCredential) throws {
        let request = query(credential.device.id)
        let attributes: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(credential),
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        ]
        var status = SecItemUpdate(request as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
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
