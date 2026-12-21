import Foundation

/// A verified channel belongs to exactly one device. A route carries no
/// bearer token, relay access code or transient encryption material.
enum DeviceConnection: Sendable {
    case local(AgentAPI)
    case relay

    var mode: ConnectionMode {
        switch self {
        case .local: return .local
        case .relay: return .relay
        }
    }

    struct Reading: Sendable {
        let connection: DeviceConnection
        let snapshot: Snapshot
    }

    static func validAccess(_ value: String) -> Bool {
        value.utf8.count == 43 && value.utf8.allSatisfy {
            (48...57).contains($0) || (65...90).contains($0) ||
                (97...122).contains($0) || $0 == 45 || $0 == 95
        }
    }

    // Called once per command, on the channel verified by the last state
    // read. Only a future GET may select another transport after a failure.
    func request(
        _ path: String, for entry: DeviceCredential, method: String = "GET", body: Data? = nil
    ) async throws -> Data {
        try Task.checkCancellation()
        guard entry.mode == nil || entry.mode == .automatic || entry.mode == mode else {
            throw AgentError.offline
        }
        switch self {
        case .local(let api):
            guard api.fingerprint == entry.device.fingerprint else { throw AgentError.identity }
            return try await api.request(path, method: method, token: entry.token, body: body)
        case .relay:
            guard path != "/v1/remote", path != "/v1/pair" || method == "DELETE",
                  let access = entry.relayAccess, Self.validAccess(access)
            else { throw AgentError.message("请先在本地连接时设置中继。") }
            let relay = try RemoteRelay(deviceID: entry.device.id, token: entry.token, access: access)
            return try await relay.request(path, method: method, body: body)
        }
    }

    private static func read(
        _ entry: DeviceCredential, route: ConnectionMode, connected: Bool
    ) async throws -> Reading {
        let channel: DeviceConnection
        let data: Data
        switch route {
        case .local:
            let (api, bytes) = try await AgentAPI.localState(entry, connected: connected)
            channel = .local(api)
            data = bytes
        case .relay:
            channel = .relay
            data = try await channel.request("/v1/state", for: entry)
        case .automatic:
            throw AgentError.offline
        }
        try Task.checkCancellation()
        let value = try AgentStore.decodeSnapshot(data, expectedID: entry.device.id)
        return Reading(connection: channel, snapshot: value)
    }

    static func sync(_ entry: DeviceCredential, active: ConnectionMode?) async throws -> Reading {
        let mode = entry.mode ?? .automatic
        if mode == .relay {
            return try await read(entry, route: .relay, connected: active == .relay)
        }
        guard mode == .automatic, let access = entry.relayAccess, validAccess(access) else {
            return try await read(entry, route: .local, connected: active == .local)
        }
        return try await firstVerified(preferRelay: active == .relay) { route in
            try await read(entry, route: route, connected: active == route)
        }
    }

    // Only state reads race. On a healthy LAN they finish before the relay
    // starts. Once away from home, give the established relay a head start.
    static func firstVerified(
        preferRelay: Bool, load: @escaping @Sendable (ConnectionMode) async throws -> Reading
    ) async throws -> Reading {
        let winner = await withTaskGroup(of: Result<Reading, AgentError>.self) { group in
            for route in [ConnectionMode.local, .relay] {
                group.addTask {
                    do {
                        if route == .relay && !preferRelay {
                            try await Task.sleep(for: .milliseconds(500))
                        } else if route == .local && preferRelay {
                            try await Task.sleep(for: .seconds(5))
                        }
                        try Task.checkCancellation()
                        return .success(try await load(route))
                    } catch let error as AgentError {
                        return .failure(error)
                    } catch {
                        return .failure(.offline)
                    }
                }
            }
            var failure = AgentError.offline
            for await result in group {
                switch result {
                case .success:
                    group.cancelAll()
                    return result
                case .failure(.offline):
                    break
                case .failure(let reason):
                    failure = reason
                }
            }
            return .failure(failure)
        }
        try Task.checkCancellation()
        return try winner.get()
    }
}
