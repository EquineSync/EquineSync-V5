import Capacitor
import GoogleSignIn
import UIKit

/// A single interactive Google identity proof for the EquineSync account sign-in.
@objc(GoogleAccountSignInPlugin)
public class GoogleAccountSignInPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "GoogleAccountSignInPlugin"
    public let jsName = "EquineSyncGoogleAccount"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "signIn", returnType: CAPPluginReturnPromise)
    ]

    // The SDK is a singleton. Its presentation, callback and completion run on the main queue.
    private static var awaitingGoogle = false

    static func handleAccountCallback(_ url: URL) -> Bool {
        guard awaitingGoogle,
              let iosID = Bundle.main.object(forInfoDictionaryKey: "GIDClientID") as? String,
              url.scheme == iosID.split(separator: ".").reversed().joined(separator: ".") else {
            return false
        }
        // The SDK handles /oauth2callback and managed-device callbacks. The Gmail
        // flow uses /oauth2redirect on this same scheme and falls through.
        return GIDSignIn.sharedInstance.handle(url)
    }

    @objc func signIn(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard !Self.awaitingGoogle else {
                call.reject("Google account sign-in is already open.")
                return
            }
            guard let presenter = self.bridge?.viewController,
                  let iosID = Bundle.main.object(forInfoDictionaryKey: "GIDClientID") as? String,
                  !iosID.isEmpty,
                  let serverID = call.getString("clientId"), !serverID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  let nonce = call.getString("nonce"), !nonce.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                call.reject("Google account sign-in needs a fresh challenge.")
                return
            }
            let sdk = GIDSignIn.sharedInstance
            sdk.configuration = GIDConfiguration(clientID: iosID, serverClientID: serverID)
            Self.awaitingGoogle = true
            sdk.signIn(withPresenting: presenter, hint: nil, additionalScopes: nil, nonce: nonce) { result, error in
                let idToken = result?.user.idToken?.tokenString
                // The SDK saves auth state itself. EquineSync only needs this one ID token.
                sdk.signOut()
                Self.awaitingGoogle = false
                if let error = error as NSError? {
                    if error.domain == kGIDSignInErrorDomain && error.code == GIDSignInError.canceled.rawValue {
                        call.reject("Google account sign-in was canceled.", "canceled")
                    } else {
                        call.reject("Google account sign-in did not complete.")
                    }
                    return
                }
                guard let idToken, !idToken.isEmpty else {
                    call.reject("Google account sign-in did not return an ID token.")
                    return
                }
                call.resolve(["idToken": idToken])
            }
        }
    }
}
