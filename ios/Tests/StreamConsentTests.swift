import Foundation
import Security
import XCTest
@testable import AgentX

final class StreamConsentTests: XCTestCase {
    // Windows-generated fixture with a synthetic phone token and salt 00...1f.
    private let issued = Date(timeIntervalSince1970: 1_800_000_000)
    private let proof = Data(base64Encoded:
        "AQAAAABrSdIAAAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh+ft3g+7AwpnqC0LxctaZoqrrWrZFz3gcslmyf/7WOkRA=="
    )!

    private func paired(token: String = String(repeating: "M", count: 43)) -> DeviceCredential {
        let device = PairedDevice(id: "d364c9d1-e3e9-4920-9e10-f448bd14f341", name: "Fixture",
                                  urls: ["https://fixture.local:47261"], fingerprint: String(repeating: "ab", count: 32))
        return DeviceCredential(device: device, token: token, relayAccess: String(repeating: "Z", count: 43),
                                mode: .automatic, relayOptOut: false, relayVersion: 2)
    }

    func testLegacyCredentialsPreserveModePairingAndPrimaryAccess() throws {
        let current = paired()
        let data = try JSONSerialization.data(withJSONObject: [
            "device": ["id": current.device.id, "name": current.device.name, "urls": current.device.urls,
                       "fingerprint": current.device.fingerprint] as [String: Any],
            "token": current.token, "mode": "auto", "relayOptOut": false, "relayVersion": 2,
            "relayAccess": try XCTUnwrap(current.relayAccess)
        ] as [String: Any])
        let legacy = try JSONDecoder().decode(DeviceCredential.self, from: data)
        XCTAssertEqual(legacy, current)
        XCTAssertNil(legacy.streamEnabled)
        XCTAssertNil(legacy.streamConsentIssuedAt)
        let consent = try XCTUnwrap(StreamConsent(proof, now: issued))
        var expected = legacy
        expected.streamEnabled = true
        expected.streamConsentIssuedAt = 1_800_000_000
        XCTAssertEqual(consent.applying(to: legacy), expected)
        let encoded = try JSONEncoder().encode(expected)
        XCTAssertEqual(try JSONDecoder().decode(DeviceCredential.self, from: encoded), expected)
        let modes: [ConnectionMode?] = [nil, .automatic, .relay]
        for mode in modes {
            var older = current
            older.mode = mode
            older.device.id = older.device.id.uppercased()
            older.device.fingerprint = older.device.fingerprint.uppercased()
            let updated = try XCTUnwrap(consent.applying(to: older))
            XCTAssertEqual(updated.mode, older.mode)
            XCTAssertEqual(updated.device, older.device)
            XCTAssertEqual(updated.relayVersion, 2)
        }
    }

    func testAllProofBytesAreAuthenticatedAndSizeIsExact() {
        XCTAssertEqual(proof.count, 73)
        for i in proof.indices {
            var altered = proof
            altered[i] ^= 1
            XCTAssertNil(StreamConsent(altered, now: issued)?.applying(to: paired()), "Changed byte \(i)")
        }
        for malformed in [Data(), Data(proof.dropLast()), proof + Data([0]), Data(count: 73)] {
            XCTAssertNil(StreamConsent(malformed, now: issued))
        }
    }

    func testExpiryFutureSkewAndInvalidSystemClock() {
        let allowed: [TimeInterval] = [-300, 0, 30 * 86_400]
        for seconds in allowed {
            let now = issued.addingTimeInterval(seconds)
            XCTAssertEqual(StreamConsent(proof, now: now)?.applying(to: paired())?.streamEnabled, true)
        }
        let invalid: [TimeInterval] = [-300.5, 30 * 86_400 + 0.5, .infinity, -.infinity, .nan]
        for seconds in invalid {
            XCTAssertNil(StreamConsent(proof, now: issued.addingTimeInterval(seconds)))
        }
        var overflow = proof
        overflow.replaceSubrange(1..<9, with: repeatElement(UInt8.max, count: 8))
        XCTAssertNil(StreamConsent(overflow, now: issued))
    }

    func testOnlyTheBoundPairingCanImport() throws {
        let consent = try XCTUnwrap(StreamConsent(proof, now: issued))
        var wrongDevice = paired()
        wrongDevice.device.id = UUID().uuidString.lowercased()
        var malformed = paired()
        malformed.device.id = "not-a-uuid"
        var rotated = paired()
        rotated.device.fingerprint = String(repeating: "ac", count: 32)
        var invalidPin = paired()
        invalidPin.device.fingerprint = String(repeating: "z", count: 64)
        for other in [wrongDevice, malformed, rotated, invalidPin, paired(token: ""),
                      paired(token: String(repeating: "m", count: 43)),
                      paired(token: String(repeating: "M", count: 42) + "=")] {
            XCTAssertNil(consent.applying(to: other))
        }
    }

    func testOptOutPendingDisableLocalOnlyAndConsumedProofWin() throws {
        let consent = try XCTUnwrap(StreamConsent(proof, now: issued))
        var local = paired(), withdrawn = paired(), pending = paired(), disabled = paired()
        local.mode = .local
        withdrawn.relayOptOut = true
        pending.pendingStreamOff = true
        disabled.streamEnabled = false
        let enabled = try XCTUnwrap(consent.applying(to: paired()))
        var synchronized = enabled
        synchronized.streamEnabled = nil
        var newer = paired()
        newer.streamConsentIssuedAt = 1_800_000_001
        for current in [local, withdrawn, pending, disabled, enabled, synchronized, newer] {
            XCTAssertNil(consent.applying(to: current))
        }
    }

    func testMissingOrMalformedBundleResourceLeavesOlderPhoneUnchanged() throws {
        let fixtures: [Data?] = [nil, Data(proof.dropLast()), proof]
        for bytes in fixtures {
            let directory = FileManager.default.temporaryDirectory.appendingPathComponent(
                UUID().uuidString + ".bundle", isDirectory: true
            )
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
            defer { try? FileManager.default.removeItem(at: directory) }
            let info = ["CFBundleIdentifier": "test.agentx." + UUID().uuidString,
                        "CFBundlePackageType": "BNDL", "CFBundleVersion": "1"]
            try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
                .write(to: directory.appendingPathComponent("Info.plist"))
            if let bytes {
                try bytes.write(to: directory.appendingPathComponent("AgentXStreamConsent.bin"))
            }
            let bundle = try XCTUnwrap(Bundle(url: directory))
            let candidate = StreamConsent.bundled(in: bundle, now: issued)?.applying(to: paired())
            if bytes == proof { XCTAssertEqual(candidate?.streamEnabled, true) }
            else { XCTAssertNil(candidate) }
        }
    }

    func testFirstCellularReadCanSkipTheBlockedSiteAndLAN() async throws {
        let migrated = try XCTUnwrap(StreamConsent(proof, now: issued)?.applying(to: paired()))
        let snapshot = Snapshot(deviceId: migrated.device.id, name: "Fixture", version: "2.1.3",
                                protocolVersion: 1, updatedAt: 1, harnesses: [], projects: [], tasks: [], usage: [])
        let result = try await DeviceConnection.sync(migrated, active: nil, network: .cellular) { entry, mode, _ in
            XCTAssertEqual(mode, .relay)
            return try await DeviceConnection.external(entry) { route in
                guard route == .stream else {
                    XCTFail("The first cellular read should not depend on the private site")
                    throw AgentError.network(.relayBlocked)
                }
                return .init(connection: .stream, snapshot: snapshot)
            }
        }
        XCTAssertTrue(result.connection.isStream)
        XCTAssertEqual(result.snapshot.deviceId, migrated.device.id)
    }

    #if DEBUG && targetEnvironment(simulator)
    func testIsolatedKeychainMigrationCannotInsertOrOverwriteANewerPreference() async throws {
        guard Bundle.main.object(forInfoDictionaryKey: "AgentXTLSFixture") != nil else {
            throw XCTSkip("Run with the disposable CI simulator.")
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "com.pengkele.agentx.v1.devices",
            kSecAttrSynchronizable as String: false
        ]
        let status = SecItemCopyMatching(query as CFDictionary, nil)
        if status == errSecSuccess { throw XCTSkip("This test uses an empty simulator Keychain.") }
        guard status == errSecItemNotFound else { throw AgentError.credentials }
        let legacy = paired()
        let consent = try XCTUnwrap(StreamConsent(proof, now: issued))
        XCTAssertEqual(DeviceStorage.importing(consent, for: legacy), legacy)
        XCTAssertTrue(try DeviceStorage.credentials().isEmpty)
        try DeviceStorage.save(legacy)
        defer { try? DeviceStorage.remove(legacy.device.id) }
        XCTAssertEqual(DeviceStorage.importing(nil, for: legacy), legacy)
        let migrated = DeviceStorage.importing(consent, for: legacy)
        XCTAssertEqual(migrated.streamEnabled, true)
        let restored = try await DeviceStorage.restore()
        XCTAssertEqual(restored.first?.0, migrated)
        var disabled = migrated
        disabled.streamEnabled = false
        disabled.pendingStreamOff = true
        try DeviceStorage.save(disabled)
        XCTAssertEqual(DeviceStorage.importing(consent, for: legacy), disabled)
        XCTAssertEqual(try DeviceStorage.credentials(), [disabled])
    }
    #endif
}
