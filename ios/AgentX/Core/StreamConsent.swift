import CryptoKit
import Foundation

/// Optional, locally packaged permission for one existing phone/PC pairing.
/// The resource contains a version, issue time, salt and authentication tag.
/// It cannot supply a missing credential or establish a new pairing.
struct StreamConsent: Sendable {
    private static let size = 73
    private let header: Data
    private let tag: Data
    private let issued: UInt64

    init?(_ data: Data, now: Date = Date()) {
        guard data.count == Self.size, data.first == 1 else { return nil }
        let seconds = data.dropFirst().prefix(8).reduce(UInt64(0)) { ($0 << 8) | UInt64($1) }
        let age = now.timeIntervalSince1970 - TimeInterval(seconds)
        guard age.isFinite, age >= -300, age <= 30 * 86_400 else { return nil }
        issued = seconds
        header = Data(data.prefix(41))
        tag = Data(data.suffix(32))
    }

    static func bundled(in bundle: Bundle = .main, now: Date = Date()) -> Self? {
        guard let url = bundle.url(forResource: "AgentXStreamConsent", withExtension: "bin"),
              url.deletingLastPathComponent().standardizedFileURL.path == bundle.bundleURL.standardizedFileURL.path,
              let info = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]),
              info.isRegularFile == true, info.isSymbolicLink != true, info.fileSize == size,
              let data = try? Data(contentsOf: url, options: .uncached) else { return nil }
        return Self(data, now: now)
    }

    func applying(to current: DeviceCredential) -> DeviceCredential? {
        let device = current.device
        guard current.canImportStreamConsent, (current.streamConsentIssuedAt ?? 0) < issued,
              DeviceConnection.validAccess(current.token),
              let uuid = UUID(uuidString: device.id), uuid.uuidString.lowercased() == device.id.lowercased(),
              device.fingerprint.utf8.count == 64, device.fingerprint.utf8.allSatisfy({
                  (48...57).contains($0) || (65...70).contains($0) || (97...102).contains($0)
              }) else { return nil }

        let key = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: SHA256.hash(data: Data(current.token.utf8))),
            salt: Data(header.suffix(32)), info: Data("AgentX/relay/v2/stream-consent/v1".utf8),
            outputByteCount: 32
        )
        var message = header
        message.append(contentsOf: "AgentX/consent/ppng.io/v1/".utf8)
        message.append(contentsOf: device.id.lowercased().utf8)
        message.append(0x2f)
        message.append(contentsOf: device.fingerprint.lowercased().utf8)
        guard HMAC<SHA256>.isValidAuthenticationCode(tag, authenticating: message, using: key) else {
            return nil
        }
        var updated = current
        updated.streamEnabled = true
        updated.streamConsentIssuedAt = issued
        return updated
    }
}
