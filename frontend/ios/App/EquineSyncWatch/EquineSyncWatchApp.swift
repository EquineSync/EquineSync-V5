import SwiftUI

/// EquineSync on Apple Watch (FF-48-R004; founder decision A27): a glance at
/// today's work and a "Seen" acknowledgement. Dormant: it shows content only
/// when the paired iPhone is signed in and the server has AI_FEATURES=watch.
@main
struct EquineSyncWatchApp: App {
    var body: some Scene {
        WindowGroup {
            GlanceView()
        }
    }
}
