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

/// NWPathMonitor also publishes changes to metadata (especially on cellular
/// and tunnels). Only a transport change should supersede an in-flight read.
struct NetworkRoute {
    private(set) var network: DeviceNetwork = .unknown
    private(set) var revision = UUID()

    mutating func move(to next: DeviceNetwork) -> Bool {
        // .unknown is an explicit foreground/background boundary.
        guard next == .unknown || next != network else { return false }
        network = next
        revision = UUID()
        return true
    }
}

/// A verified channel belongs to exactly one device. A route carries no
/// bearer token, relay access code or transient encryption material.
enum DeviceConnection: Sendable {
    case local(AgentAPI)
    case relay
    case stream

    var isStream: Bool {
        if case .stream = self { return true }
        return false
    }

    var mode: ConnectionMode {
        switch self {
        case .local: return .local
        case .relay, .stream: return .relay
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

    static let missingRelay = AgentError.message("iPhone 尚未启用该中继。可在设备详情开启备用中继，或扫描电脑的外网码。")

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
        case .stream:
            guard entry.streamEnabled == true, entry.relayOptOut != true,
                  RemoteRelay.permits(path, method: method) else { throw Self.missingRelay }
            let stream = try StreamRelay(deviceID: entry.device.id, token: entry.token)
            return try await stream.request(path, method: method, body: body)
        }
    }

    enum Path: Sendable { case site, stream }
    typealias ExternalRead = @Sendable (Path) async throws -> Reading

    // Only authenticated snapshot GETs participate in the race. Keep the
    // winning transport as part of Reading so a later mutation uses it once.
    static func external(
        _ entry: DeviceCredential, only: Path? = nil, preferStream: Bool = true,
        reader: ExternalRead? = nil
    ) async throws -> Reading {
        guard entry.hasRemoteRoute else { throw missingRelay }
        let order: [Path] = preferStream ? [.stream, .site] : [.site, .stream]
        let routes = order.filter { path in
            (only == nil || path == only) && (path == .stream ? entry.streamEnabled == true : entry.hasRelay)
        }
        guard let first = routes.first else { throw missingRelay }
        let load: ExternalRead = { path in
            try Task.checkCancellation()
            let result: Reading
            if let reader {
                result = try await reader(path)
            } else {
                let route: DeviceConnection = path == .stream ? .stream : .relay
                let bytes = try await route.request("/v1/state", for: entry)
                let value = try AgentStore.decodeSnapshot(bytes, expectedID: entry.device.id)
                result = Reading(connection: route, snapshot: value)
            }
            try Task.checkCancellation()
            guard result.connection.mode == .relay, result.connection.isStream == (path == .stream),
                  result.snapshot.deviceId == entry.device.id else { throw AgentError.identity }
            guard result.snapshot.protocolVersion == 1 else { throw AgentError.incompatible }
            return result
        }
        guard routes.count > 1 else { return try await load(first) }
        let winner = await withTaskGroup(of: Result<Reading, AgentError>.self,
                                         returning: Result<Reading, AgentError>.self) { group in
            for path in routes {
                group.addTask {
                    do {
                        if path != first { try await Task.sleep(for: .milliseconds(1800)) }
                        return .success(try await load(path))
                    } catch let issue as AgentError { return .failure(issue) }
                    catch { return .failure(.offline) }
                }
            }
            var reason: AgentError = .offline
            for await reply in group {
                switch reply {
                case .success, .failure(.rejected(401, _)):
                    group.cancelAll()
                    return reply
                case .failure(let error):
                    // Surface the independent route failure rather than
                    // encouraging re-pairing when Sites is inaccessible.
                    if case .network(.streamTimeout) = reason { continue }
                    if case .network(.streamUnavailable) = reason { continue }
                    reason = error
                }
            }
            return .failure(reason)
        }
        try Task.checkCancellation()
        return try winner.get()
    }

    private static func read(
        _ entry: DeviceCredential, route: ConnectionMode, connected: Bool, preferStream: Bool = true
    ) async throws -> Reading {
        let channel: DeviceConnection
        let data: Data
        switch route {
        case .local:
            let (api, bytes) = try await AgentAPI.localState(entry, connected: connected)
            channel = .local(api)
            data = bytes
        case .relay:
            return try await external(entry, preferStream: preferStream)
        case .automatic:
            throw AgentError.offline
        }
        try Task.checkCancellation()
        let value = try AgentStore.decodeSnapshot(data, expectedID: entry.device.id)
        return Reading(connection: channel, snapshot: value)
    }

    typealias Reader = @Sendable (DeviceCredential, ConnectionMode, Bool) async throws -> Reading

    /// Retry only authenticated state GETs. Commands, pairing and user-initiated
    /// diagnostics never enter this loop. A fresh read uses a fresh envelope.
    static func pollState(
        _ entry: DeviceCredential, active: ConnectionMode?, network: DeviceNetwork,
        preferStream: Bool, reader: Reader? = nil,
        waitToRetry: @MainActor @Sendable (Duration) async throws -> Bool
    ) async throws -> Reading {
        if let issue = network.failure { throw issue }
        let delays: [Duration] = [.milliseconds(900), .seconds(3)]
        var retries = 0
        while true {
            try Task.checkCancellation()
            do {
                let reading = try await sync(entry, active: retries == delays.count ? nil : active, network: network,
                                             preferStream: preferStream, reader: reader)
                try Task.checkCancellation()
                return reading
            } catch let issue as AgentError {
                try Task.checkCancellation()
                switch issue {
                case .offline, .relayNoReply, .network(.interrupted), .network(.disconnected),
                     .network(.localRoute), .network(.relayDNS), .network(.relayTimeout),
                     .network(.relayUnreachable), .network(.relayBusy), .network(.streamTimeout),
                     .network(.streamUnavailable), .rejected(408, _), .rejected(502...504, _):
                    break
                default: throw issue
                }
                guard retries < delays.count, try await waitToRetry(delays[retries]) else { throw issue }
                retries += 1
            }
        }
    }

    // Explicit test, independent of the current preference and LAN reachability.
    static func verifiedRelay(_ entry: DeviceCredential, only: Path? = nil, reader: Reader? = nil) async throws -> Reading {
        guard entry.hasRemoteRoute else { throw missingRelay }
        var probe = entry
        probe.mode = .relay
        let result: Reading
        if let reader { result = try await reader(probe, .relay, false) }
        else { result = try await external(probe, only: only) }
        guard result.connection.mode == .relay, result.snapshot.deviceId == entry.device.id else {
            throw AgentError.identity
        }
        if let only, result.connection.isStream != (only == .stream) { throw AgentError.identity }
        guard result.snapshot.protocolVersion == 1 else { throw AgentError.incompatible }
        return result
    }

    static func sync(
        _ entry: DeviceCredential, active: ConnectionMode?,
        network: DeviceNetwork = .unknown, preferStream: Bool = true, reader: Reader? = nil
    ) async throws -> Reading {
        if let issue = network.failure { throw issue }
        let mode = entry.mode ?? .automatic
        let load: @Sendable (ConnectionMode) async throws -> Reading = { route in
            if let reader { return try await reader(entry, route, active == route) }
            return try await read(entry, route: route, connected: active == route, preferStream: preferStream)
        }
        if mode == .relay { return try await load(.relay) }
        if mode == .local { return try await load(.local) }
        guard entry.hasRemoteRoute else {
            if network == .cellular && !hasOverlayAddress(entry) {
                throw missingRelay
            }
            return try await load(.local)
        }
        if (network == .cellular || (network == .privateTunnel && active == .relay)),
           !hasOverlayAddress(entry) {
            // No LAN sweep on a carrier network. On a VPN, give the proven
            // relay one quick retry before the final fresh-route attempt.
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
                case .failure(.rejected(401, let detail)):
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
