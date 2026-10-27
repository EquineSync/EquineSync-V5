import Foundation
import WatchConnectivity

/// The watch's only way to EquineSync: a message to the paired iPhone, which
/// answers with its own session (App/Voice/WatchBridge.swift). No sign-in, token
/// or account data is stored on the watch.
final class PhoneLink: NSObject, WCSessionDelegate {
    static let shared = PhoneLink()

    enum Failure: Error, CustomStringConvertible {
        case unreachable
        case refused(String)

        var description: String {
            switch self {
            case .unreachable: return "Open EquineSync on your iPhone, then try again."
            case .refused(let message): return message
            }
        }
    }

    func activate() {
        guard WCSession.isSupported() else { return }
        WCSession.default.delegate = self
        WCSession.default.activate()
    }

    func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState, error: Error?) {}

    /// Sends one request to the iPhone and returns the server's JSON object.
    func ask(_ message: [String: Any]) async throws -> [String: Any] {
        let session = WCSession.default
        guard session.activationState == .activated, session.isReachable else { throw Failure.unreachable }
        let reply: [String: Any] = try await withCheckedThrowingContinuation { continuation in
            session.sendMessage(message, replyHandler: { continuation.resume(returning: $0) },
                                errorHandler: { _ in continuation.resume(throwing: Failure.unreachable) })
        }
        guard reply["ok"] as? Bool == true, let text = reply["json"] as? String, let data = text.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw Failure.refused(reply["error"] as? String ?? "EquineSync couldn't answer. Use your iPhone.")
        }
        return json
    }
}
