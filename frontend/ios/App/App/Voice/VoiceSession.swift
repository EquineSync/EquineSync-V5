import Foundation
import Security

/// The signed-in session Siri intents use, copied from the web app by the
/// EquineSyncSession plugin and stored in this device's Keychain.
///
/// - Readable only while the device is unlocked, so every Siri action needs an
///   unlocked iPhone (FF-48-R003).
/// - Cleared on sign-out and whenever the server rejects the token.
/// - Holds the short-lived access token only, never the refresh token. When it
///   expires, Siri asks the person to open EquineSync.
struct VoiceSession: Codable, Equatable {
    let apiBase: String
    let token: String
    let barnId: String?
    let userId: String
    let savedAt: Date

    private static let service = "com.equinesync.app.voice-session"
    private static let account = "current"

    /// Only HTTPS API hosts, or a local development server, are accepted.
    static func isAllowedAPIBase(_ value: String) -> Bool {
        guard let url = URL(string: value), let host = url.host else { return false }
        if url.scheme == "https" { return true }
        return url.scheme == "http" && (host == "localhost" || host == "127.0.0.1")
    }

    static func save(_ session: VoiceSession) -> Bool {
        guard isAllowedAPIBase(session.apiBase), !session.token.isEmpty,
              let data = try? JSONEncoder().encode(session) else { return false }
        clear()
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            kSecValueData as String: data,
        ]
        return SecItemAdd(query as CFDictionary, nil) == errSecSuccess
    }

    static func load() -> VoiceSession? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data else { return nil }
        return try? JSONDecoder().decode(VoiceSession.self, from: data)
    }

    @discardableResult
    static func clear() -> Bool {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let status = SecItemDelete(query as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound
    }
}
