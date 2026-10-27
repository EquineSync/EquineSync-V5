import Foundation
import WatchConnectivity

/// The paired Apple Watch's link to EquineSync (FF-48-R004; founder decision A27).
///
/// The watch never holds a sign-in. It asks this iPhone, which answers with its
/// own session through VoiceAPI (origin "watch"): a small glance, or an
/// acknowledgement that records "seen on the watch", never completion. The
/// server answers 404 unless AI_FEATURES names "watch". Replies carry the
/// server's JSON as a string, because JSON null is not a property-list value.
final class WatchBridge: NSObject, WCSessionDelegate {
    static let shared = WatchBridge()

    func activate() {
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        session.delegate = self
        session.activate()
    }

    func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState, error: Error?) {}
    func sessionDidBecomeInactive(_ session: WCSession) {}
    func sessionDidDeactivate(_ session: WCSession) { session.activate() }

    func session(_ session: WCSession, didReceiveMessage message: [String: Any], replyHandler: @escaping ([String: Any]) -> Void) {
        Task { replyHandler(await Self.answer(message)) }
    }

    static func answer(_ message: [String: Any]) async -> [String: Any] {
        do {
            let api = try VoiceAPI.current(origin: "watch")
            switch message["op"] as? String {
            case "glance":
                return reply(try await api.send("GET", "/watch/glance"))
            case "ack":
                guard let kind = message["target_kind"] as? String, ["task", "alert"].contains(kind),
                      let target = message["target_id"] as? String, !target.isEmpty,
                      let request = message["request_id"] as? String, !request.isEmpty else {
                    return ["ok": false, "error": "That request was not understood."]
                }
                return reply(try await api.send("POST", "/watch/acknowledgements",
                                                 body: ["request_id": request, "target_kind": kind, "target_id": target]))
            default:
                return ["ok": false, "error": "That request was not understood."]
            }
        } catch {
            return ["ok": false, "error": (error as? VoiceAPIError)?.description ?? VoiceAPIError.server.description]
        }
    }

    private static func reply(_ json: Any) -> [String: Any] {
        guard let data = try? JSONSerialization.data(withJSONObject: json), let text = String(data: data, encoding: .utf8) else {
            return ["ok": false, "error": VoiceAPIError.server.description]
        }
        return ["ok": true, "json": text]
    }
}
