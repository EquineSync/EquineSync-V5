import AppIntents
import Foundation

// Tier A (siri-build-plan.md): read-only answers. They still need an unlocked
// iPhone, because the session is stored WhenUnlocked, and spoken replies leave
// out private people's details and minors' names.

@available(iOS 16.0, *)
private func speak(_ text: String) -> some IntentResult & ProvidesDialog {
    .result(dialog: IntentDialog(stringLiteral: text))
}

@available(iOS 16.0, *)
private func spoken(_ error: Error) -> String {
    (error as? VoiceAPIError)?.description ?? VoiceAPIError.server.description
}

/// Short spoken list of task titles: "Hay for June, Turnout for Kestrel and 3 more".
func voiceList(_ titles: [String], limit: Int = 3) -> String {
    let shown = titles.prefix(limit)
    let rest = titles.count - shown.count
    var text = shown.joined(separator: ", ")
    if rest > 0 { text += " and \(rest) more" }
    return text
}

@available(iOS 16.0, *)
struct TodayListIntent: AppIntent {
    static var title: LocalizedStringResource = "What's on my list today"
    static var description = IntentDescription("Reads today's barn tasks: overdue, due now and coming up.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/tasks/today")
            let groups = (json as? [String: Any])?["groups"] as? [String: [[String: Any]]] ?? [:]
            func titles(_ key: String) -> [String] { (groups[key] ?? []).compactMap { $0["title"] as? String } }
            let overdue = titles("overdue_critical"), now = titles("due_now"), soon = titles("upcoming_next_4h")
            let later = (groups["later_today"] ?? []).count
            if overdue.isEmpty && now.isEmpty && soon.isEmpty && later == 0 {
                return speak("Nothing is left on today's list.")
            }
            var parts: [String] = []
            if !overdue.isEmpty { parts.append("\(overdue.count) overdue: \(voiceList(overdue))") }
            if !now.isEmpty { parts.append("\(now.count) due now: \(voiceList(now))") }
            if !soon.isEmpty { parts.append("\(soon.count) in the next four hours") }
            if later > 0 { parts.append("\(later) later today") }
            return speak(parts.joined(separator: ". ") + ".")
        } catch {
            return speak(spoken(error))
        }
    }
}

@available(iOS 16.0, *)
struct HorseTasksIntent: AppIntent {
    static var title: LocalizedStringResource = "What's left for a horse today"
    static var description = IntentDescription("Reads what is still to do today for one horse.")

    @Parameter(title: "Horse", requestValueDialog: "Which horse?")
    var horse: HorseEntity

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/tasks/today")
            let groups = (json as? [String: Any])?["groups"] as? [String: [[String: Any]]] ?? [:]
            let open = ["overdue_critical", "due_now", "upcoming_next_4h", "later_today"].flatMap { groups[$0] ?? [] }
            let mine = open.filter { (($0["linked_horse_ids"] as? [String]) ?? []).contains(horse.id) }
                .compactMap { $0["title"] as? String }
            if mine.isEmpty { return speak("Nothing is left for \(horse.name) today.") }
            return speak("\(horse.name) has \(mine.count) left: \(voiceList(mine, limit: 4)).")
        } catch {
            return speak(spoken(error))
        }
    }
}

@available(iOS 16.0, *)
struct WhereIsHorseIntent: AppIntent {
    static var title: LocalizedStringResource = "Where is a horse"
    static var description = IntentDescription("Says the horse's stall or current turnout from the barn location board.")

    @Parameter(title: "Horse", requestValueDialog: "Which horse?")
    var horse: HorseEntity

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/voice/horses/\(horse.id)/location")
            let body = json as? [String: Any] ?? [:]
            if body["ambiguous"] as? Bool == true {
                return speak("More than one horse in the barn has that name on the board. Check the location board in the app.")
            }
            let locations = body["locations"] as? [[String: Any]] ?? []
            guard let place = locations.first else {
                return speak("The location board doesn't show \(horse.name) right now.")
            }
            if place["location_type"] as? String == "pasture" {
                let pasture = place["pasture"] as? String ?? "a pasture"
                let planned = place["planned"] as? Bool == true
                return speak(planned ? "\(horse.name) is planned for \(pasture)." : "\(horse.name) is out in \(pasture).")
            }
            let stall = place["stall_id"] as? String ?? ""
            let area = place["barn_area"] as? String ?? ""
            return speak("\(horse.name) is in stall \(stall)\(area.isEmpty ? "" : ", \(area)").")
        } catch {
            return speak(spoken(error))
        }
    }
}

@available(iOS 16.0, *)
struct ClockStatusIntent: AppIntent {
    static var title: LocalizedStringResource = "Am I clocked in"
    static var description = IntentDescription("Says whether you have an open time entry.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/staff-portal/my-work")
            let entries = (json as? [String: Any])?["time_entries"] as? [[String: Any]] ?? []
            let open = entries.first { entry in
                let data = entry["data"] as? [String: Any] ?? entry
                let out = (data["clock_out"] as? String) ?? ""
                return out.isEmpty && entry["archived_at"] == nil
            }
            return speak(open == nil ? "You're not clocked in." : "You're clocked in.")
        } catch {
            return speak(spoken(error))
        }
    }
}

@available(iOS 16.0, *)
struct MyLessonsIntent: AppIntent {
    static var title: LocalizedStringResource = "What lessons do I have today"
    static var description = IntentDescription("Reads today's lesson times.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/lessons")
            let rows = (json as? [[String: Any]]) ?? ((json as? [String: Any])?["lessons"] as? [[String: Any]]) ?? []
            let iso = ISO8601DateFormatter()
            let calendar = Calendar.current
            let times = rows.compactMap { row -> Date? in
                guard let raw = row["start_time"] as? String, row["status"] as? String != "cancelled" else { return nil }
                return iso.date(from: raw)
            }.filter { calendar.isDateInToday($0) }.sorted()
            if times.isEmpty { return speak("You have no lessons today.") }
            let fmt = DateFormatter()
            fmt.timeStyle = .short
            fmt.dateStyle = .none
            return speak("You have \(times.count) today: \(voiceList(times.map { fmt.string(from: $0) }, limit: 5)).")
        } catch {
            return speak(spoken(error))
        }
    }
}
