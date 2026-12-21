import Foundation
import Network

/// A change of interface matters even when both paths report "satisfied".
enum DeviceNetwork: Equatable, Sendable {
    case unknown, disconnected, cellularDenied, cellular, privateTunnel, local

    init(_ path: NWPath) {
        if path.status == .unsatisfied {
            self = path.unsatisfiedReason == .cellularDenied ? .cellularDenied : .disconnected
        } else if path.usesInterfaceType(.other) {
            self = .privateTunnel
        } else if path.usesInterfaceType(.cellular) && !path.usesInterfaceType(.wifi) {
            self = .cellular
        } else {
            self = .local
        }
    }

    var failure: AgentError? {
        switch self {
        case .disconnected: return .network(.disconnected)
        case .cellularDenied: return .network(.cellularDenied)
        default: return nil
        }
    }
}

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
        var relayIssue: AgentError? = nil
    }

    static func validAccess(_ value: String) -> Bool {
        value.utf8.count == 43 && value.utf8.allSatisfy {
            (48...57).contains($0) || (65...90).contains($0) ||
                (97...122).contains($0) || $0 == 45 || $0 == 95
        }
    }

    static let missingRelay = AgentError.message("这台电脑尚未开通外网。请扫描电脑的外网码，或直连电脑后开通。")

    private static func hasOverlayAddress(_ entry: DeviceCredential) -> Bool {
        entry.device.urls.contains { url in
            guard let octets = URLComponents(string: url)?.host?.split(separator: "."),
                  octets.count == 4, octets[0] == "100", let second = Int(octets[1])
            else { return false }
            return (64...127).contains(second)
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
            else { throw Self.missingRelay }
            let relay = try RemoteRelay(deviceID: entry.device.id, token: entry.token,
                                        access: access, version: entry.relayVersion ?? 1)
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

    typealias Reader = @Sendable (DeviceCredential, ConnectionMode, Bool) async throws -> Reading

    // Explicit test, independent of the current preference and LAN reachability.
    static func verifiedRelay(_ entry: DeviceCredential, reader: Reader? = nil) async throws -> Reading {
        guard entry.hasRelay else { throw missingRelay }
        var probe = entry
        probe.mode = .relay
        let result: Reading
        if let reader { result = try await reader(probe, .relay, false) }
        else { result = try await read(probe, route: .relay, connected: false) }
        guard result.connection.mode == .relay, result.snapshot.deviceId == entry.device.id else {
            throw AgentError.identity
        }
        guard result.snapshot.protocolVersion == 1 else { throw AgentError.incompatible }
        return result
    }

    static func sync(
        _ entry: DeviceCredential, active: ConnectionMode?,
        network: DeviceNetwork = .unknown, reader: Reader? = nil
    ) async throws -> Reading {
        if let issue = network.failure { throw issue }
        let mode = entry.mode ?? .automatic
        let load: @Sendable (ConnectionMode) async throws -> Reading = { route in
            if let reader { return try await reader(entry, route, active == route) }
            return try await read(entry, route: route, connected: active == route)
        }
        if mode == .relay { return try await load(.relay) }
        if mode == .local { return try await load(.local) }
        guard entry.hasRelay, entry.relayOptOut != true else {
            if network == .cellular && !hasOverlayAddress(entry) {
                throw missingRelay
            }
            return try await load(.local)
        }
        if network == .cellular && !hasOverlayAddress(entry) {
            // No Bonjour or private IP sweep on a mobile carrier network.
            return try await load(.relay)
        }
        let preferRelay = network == .cellular || network == .privateTunnel || active == .relay
        return try await firstVerified(preferRelay: preferRelay, load: load)
    }

    // Only state reads race. On a healthy LAN they finish before the relay
    // starts. Once away from home, give the established relay a head start.
    static func firstVerified(
        preferRelay: Bool, load: @escaping @Sendable (ConnectionMode) async throws -> Reading
    ) async throws -> Reading {
        typealias Attempt = (ConnectionMode, Result<Reading, AgentError>)
        let winner = await withTaskGroup(of: Attempt.self, returning: Result<Reading, AgentError>.self) { group in
            for route in [ConnectionMode.local, .relay] {
                group.addTask {
                    do {
                        if route == .relay && !preferRelay {
                            try await Task.sleep(for: .milliseconds(500))
                        } else if route == .local && preferRelay {
                            try await Task.sleep(for: .seconds(5))
                        }
                        try Task.checkCancellation()
                        return (route, .success(try await load(route)))
                    } catch let error as AgentError {
                        return (route, .failure(error))
                    } catch {
                        return (route, .failure(.offline))
                    }
                }
            }
            var localError = AgentError.offline
            var relayError: AgentError?
            for await (route, result) in group {
                switch result {
                case .success(var reading):
                    group.cancelAll()
                    if route == .local { reading.relayIssue = relayError }
                    return .success(reading)
                case .failure(.rejected(401, let detail)) where route == .local:
                    group.cancelAll()
                    return .failure(.rejected(401, detail))
                case .failure(let reason):
                    if route == .relay { relayError = reason }
                    else { localError = reason }
                }
            }
            return .failure(relayError ?? localError)
        }
        try Task.checkCancellation()
        return try winner.get()
    }
}
