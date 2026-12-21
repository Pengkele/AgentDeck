import CryptoKit
import Foundation

/// The PC never needs the phone's stored bearer token in order to create this
/// envelope. The matching Keychain record and pinned TLS certificate are both
/// required to use it. A successful remote state read is still required to save.
enum RoamingSetup {
    private static let prefix = "agentx-roam:1:"

    static func deviceID(in text: String) -> String? {
        guard text.utf8.count == 158, text.hasPrefix(prefix) else { return nil }
        let fields = text.split(separator: ":", omittingEmptySubsequences: false)
        guard fields.count == 4, fields[3].utf8.count == 107,
              let id = UUID(uuidString: String(fields[2])),
              id.uuidString.lowercased() == String(fields[2]) else { return nil }
        return id.uuidString.lowercased()
    }

    static func open(_ text: String, for credential: DeviceCredential,
                     now: Date = Date()) throws -> DeviceCredential {
        guard let id = deviceID(in: text), credential.device.id.lowercased() == id,
              DeviceConnection.validAccess(credential.token) else { throw AgentError.invalidCode }
        let header = prefix + id + ":"
        let encoded = text.dropFirst(header.count)
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        guard let box = Data(base64Encoded: encoded + "="), box.count == 80,
              box.base64EncodedString() == encoded + "=" else { throw AgentError.invalidCode }
        let key = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: SHA256.hash(data: Data(credential.token.utf8))),
            salt: Data(id.utf8), info: Data("AgentX/relay/v2/setup".utf8), outputByteCount: 32
        )
        let aad = Data((header + credential.device.fingerprint.lowercased()).utf8)
        guard let sealed = try? AES.GCM.SealedBox(combined: box),
              let plain = try? AES.GCM.open(sealed, using: key, authenticating: aad),
              plain.count == 52, let version = plain.first, version == 1 || version == 2,
              let access = String(data: plain.suffix(43), encoding: .ascii),
              DeviceConnection.validAccess(access), access != credential.token else {
            throw AgentError.message("这个外网码与当前配对不匹配，请在原手机上重试。")
        }
        let expires = plain.dropFirst().prefix(8).reduce(UInt64(0)) { ($0 << 8) | UInt64($1) }
        let remaining = TimeInterval(expires) - now.timeIntervalSince1970
        guard remaining > 0, remaining <= 690 else {
            throw AgentError.message("外网码已过期或时间不同步，请重新打开电脑上的 AgentX。")
        }
        var updated = credential
        updated.relayAccess = access
        updated.relayVersion = Int(version)
        return updated
    }
}
