import Foundation
import Security

/// The signed-in session Siri intents use, copied from the web app by the
/// EquineSyncSession plugin and stored in this device's Keychain.
///
/// - Readable only while the device is unlocked (FF-48-R003). The intents also
///   require authentication, so Siri asks for an unlock first.
/// - Cleared on sign-out and whenever the server rejects this exact token.
/// - Holds the short-lived access token only, never the refresh token.
struct VoiceSession: Codable, Equatable {
    let apiBase: String
    let token: String
    let barnId: String?
    let userId: String
    let savedAt: Date

    enum Lookup { case session(VoiceSession), missing, locked }

    private static let service = "com.equinesync.app.voice-session"
    /// The plugin and the intents run in the app's process; one lock keeps a
    /// read-then-delete from removing a session saved in between.
    private static let lock = NSLock()
    private static let account = "current"

    /// The only API hosts a session may point at: production, the canonical
    /// staging API and its rehearsal twin. A local server only in Debug builds.
    static let allowedHosts: Set<String> = [
        "api.equine-sync.com",
        "equinesync-api-app-development.onrender.com",
        "equine-sync-financial-assurance-staging.onrender.com",
    ]

    static func isAllowedAPIBase(_ value: String) -> Bool {
        guard let parts = URLComponents(string: value), let host = parts.host?.lowercased(),
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.path == "/api" else { return false }
        if parts.scheme == "https" && parts.port == nil && allowedHosts.contains(host) { return true }
        #if DEBUG
        if parts.scheme == "http" && (host == "localhost" || host == "127.0.0.1") { return true }
        #endif
        return false
    }

    private static var baseQuery: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }

    /// Replaces the stored session in place, so a failed write never leaves
    /// the device without the previous one.
    static func save(_ session: VoiceSession) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard isAllowedAPIBase(session.apiBase), !session.token.isEmpty, !session.userId.isEmpty,
              let data = try? JSONEncoder().encode(session) else { return false }
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
        ]
        let updated = SecItemUpdate(baseQuery as CFDictionary, attributes as CFDictionary)
        if updated == errSecSuccess { return true }
        guard updated == errSecItemNotFound else { return false }
        var item = baseQuery
        attributes.forEach { item[$0.key] = $0.value }
        return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
    }

    static func lookup() -> Lookup {
        var query = baseQuery
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        if status == errSecInteractionNotAllowed { return .locked }
        guard status == errSecSuccess, let data = item as? Data,
              let session = try? JSONDecoder().decode(VoiceSession.self, from: data) else { return .missing }
        return .session(session)
    }

    static func load() -> VoiceSession? {
        if case .session(let session) = lookup() { return session }
        return nil
    }

    @discardableResult
    static func clear() -> Bool {
        lock.lock(); defer { lock.unlock() }
        return deleteItem()
    }

    private static func deleteItem() -> Bool {
        let status = SecItemDelete(baseQuery as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound
    }

    /// Clears only if the stored session still carries this token, so a late
    /// rejection of an old token never removes a newer sign-in.
    static func clear(ifToken token: String) {
        lock.lock(); defer { lock.unlock() }
        if load()?.token == token { _ = deleteItem() }
    }
}
