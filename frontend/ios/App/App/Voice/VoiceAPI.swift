import Foundation

/// What a Siri reply says when a call cannot go ahead. Messages are short and
/// safe to speak aloud; they never repeat server detail beyond its message.
enum VoiceAPIError: Error, CustomStringConvertible {
    case notSignedIn
    case locked
    case sessionExpired
    case voiceActionsOff
    case refused(String)
    case notFound
    case server
    case network

    var description: String {
        switch self {
        case .notSignedIn: return "Open EquineSync and sign in first."
        case .locked: return "Unlock your iPhone, then ask again."
        case .sessionExpired: return "Your EquineSync sign-in has expired. Open the app once, then ask again."
        case .voiceActionsOff: return "Voice actions are not turned on for your barn yet. Use the EquineSync app."
        case .refused(let message): return message
        case .notFound: return "I couldn't find that in EquineSync."
        case .server: return "EquineSync couldn't answer just now. Use the app, or try again later."
        case .network: return "I can't reach EquineSync. Check your connection and use the app."
        }
    }
}

/// Calls the ordinary EquineSync API as the signed-in person, in the barn they
/// chose, marked as coming from Siri. The server checks authority on every
/// call; this client adds nothing it would not.
struct VoiceAPI {
    let session: VoiceSession
    let urlSession: URLSession
    /// X-Client-Origin: "siri" for intents, "watch" for the paired watch's requests.
    let origin: String

    init(session: VoiceSession, urlSession: URLSession = .shared, origin: String = "siri") {
        self.session = session
        self.urlSession = urlSession
        self.origin = origin
    }

    static func current(origin: String = "siri") throws -> VoiceAPI {
        switch VoiceSession.lookup() {
        case .session(let session): return VoiceAPI(session: session, origin: origin)
        case .locked: throw VoiceAPIError.locked
        case .missing: throw VoiceAPIError.notSignedIn
        }
    }

    func request(_ method: String, _ path: String, query: [String: String] = [:],
                 body: [String: Any]? = nil) throws -> URLRequest {
        guard var components = URLComponents(string: session.apiBase + path) else { throw VoiceAPIError.server }
        if !query.isEmpty {
            components.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
        }
        guard let url = components.url else { throw VoiceAPIError.server }
        var req = URLRequest(url: url, timeoutInterval: 20)
        req.httpMethod = method
        req.setValue("Bearer \(session.token)", forHTTPHeaderField: "Authorization")
        req.setValue(origin, forHTTPHeaderField: "X-Client-Origin")
        if let barn = session.barnId { req.setValue(barn, forHTTPHeaderField: "X-Active-Barn") }
        if let body = body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        return req
    }

    /// Returns the decoded JSON object (or array) on success.
    func send(_ method: String, _ path: String, query: [String: String] = [:],
              body: [String: Any]? = nil) async throws -> Any {
        let req = try request(method, path, query: query, body: body)
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await urlSession.data(for: req)
        } catch {
            throw VoiceAPIError.network
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let json = (try? JSONSerialization.jsonObject(with: data)) ?? [:]
        switch status {
        case 200..<300:
            return json
        case 401:
            VoiceSession.clear(ifToken: session.token)  // a rejected token never lingers; a newer one stays
            throw VoiceAPIError.sessionExpired
        case 403 where Self.code(json) == "voice_actions_unavailable":
            throw VoiceAPIError.voiceActionsOff
        case 404:
            throw VoiceAPIError.notFound
        case 400..<500:
            throw VoiceAPIError.refused(Self.message(json) ?? "EquineSync didn't allow that. Use the app.")
        default:
            throw VoiceAPIError.server
        }
    }

    static func code(_ json: Any) -> String? {
        ((json as? [String: Any])?["detail"] as? [String: Any])?["code"] as? String
    }

    static func message(_ json: Any) -> String? {
        let detail = (json as? [String: Any])?["detail"]
        if let text = detail as? String { return text }
        return (detail as? [String: Any])?["message"] as? String
    }

    /// A fresh id for one intent run, so a retried run is the same request.
    static func requestId(_ prefix: String) -> String {
        "\(prefix)_\(UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased())"
    }
}
