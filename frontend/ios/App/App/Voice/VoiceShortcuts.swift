import AppIntents

/// Phrases Siri recognises without any setup. Every phrase names the app, as
/// App Shortcuts require.
@available(iOS 16.0, *)
struct EquineSyncShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: TodayListIntent(), phrases: [
            "What's on my list in \(.applicationName)",
            "What's overdue in \(.applicationName)",
            "Read today's barn list in \(.applicationName)",
        ])
        AppShortcut(intent: HorseTasksIntent(), phrases: [
            "What's left for a horse in \(.applicationName)",
        ])
        AppShortcut(intent: WhereIsHorseIntent(), phrases: [
            "Where is a horse in \(.applicationName)",
        ])
        AppShortcut(intent: ClockStatusIntent(), phrases: [
            "Am I clocked in with \(.applicationName)",
        ])
        AppShortcut(intent: MyLessonsIntent(), phrases: [
            "What lessons do I have in \(.applicationName)",
        ])
    }
}
