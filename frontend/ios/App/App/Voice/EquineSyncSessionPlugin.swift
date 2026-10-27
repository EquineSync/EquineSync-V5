import Capacitor
import Foundation

/// Copies the web app's current session to the Keychain for Siri intents
/// (frontend/src/native/voiceSession.js calls it), and clears it on sign-out.
/// The web app stays the only place that signs in; this never returns a token.
@objc(EquineSyncSessionPlugin)
public class EquineSyncSessionPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "EquineSyncSessionPlugin"
    public let jsName = "EquineSyncSession"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "setSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "clearSession", returnType: CAPPluginReturnPromise),
    ]

    @objc func setSession(_ call: CAPPluginCall) {
        guard let apiBase = call.getString("apiBase"), let token = call.getString("token"),
              let userId = call.getString("userId"), !userId.isEmpty else {
            VoiceSession.clear()
            call.reject("A complete session is required")
            return
        }
        let session = VoiceSession(apiBase: apiBase, token: token, barnId: call.getString("barnId"),
                                   userId: userId, savedAt: Date())
        if VoiceSession.save(session) {
            call.resolve()
        } else {
            // A failed refresh keeps the same person's working session in the
            // same barn (the server still rejects it once expired); a session
            // for anyone or anywhere else never stays behind.
            if let stored = VoiceSession.load(), stored.userId != userId || stored.barnId != session.barnId {
                VoiceSession.clear()
            }
            call.reject("The session could not be stored")
        }
    }

    @objc func clearSession(_ call: CAPPluginCall) {
        // A failed delete is reported so the web side retries; a token must
        // never quietly survive sign-out.
        if VoiceSession.clear() {
            call.resolve()
        } else {
            call.reject("The session could not be cleared")
        }
    }
}

/// Registers the app's own plugins with the Capacitor bridge.
class MainViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(EquineSyncSessionPlugin())
        // FF-48-R004: answers the paired watch, if any (the server keeps it off until AI_FEATURES names "watch").
        WatchBridge.shared.activate()
    }
}
