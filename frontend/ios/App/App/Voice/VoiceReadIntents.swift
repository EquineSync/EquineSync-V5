import AppIntents
import Foundation

// Tier A (siri-build-plan.md): read-only answers. Each intent requires an
// unlocked iPhone (the session is also stored WhenUnlocked), and spoken
// replies leave out private people's details and minors' names. The task
// answers are the barn's whole list, as the Today page shows it, and say so.

@available(iOS 16.0, *)
private func speak(_ text: String) -> some IntentResult & ProvidesDialog {
    .result(dialog: IntentDialog(stringLiteral: text))
}

@available(iOS 16.0, *)
private func spoken(_ error: Error) -> String {
    (error as? VoiceAPIError)?.description ?? VoiceAPIError.server.description
}

/// A lesson start time as the server accepts it (`datetime.fromisoformat`):
/// fractional seconds or not, an offset or not, "T" or a space. A time with no
/// offset is the barn's local time, as the server's own day grouping reads it.
func voiceLessonDate(_ raw: String, zone: TimeZone) -> Date? {
    var text = raw.trimmingCharacters(in: .whitespaces)
    if text.count > 10, text[text.index(text.startIndex, offsetBy: 10)] == " " {
        text.replaceSubrange(text.index(text.startIndex, offsetBy: 10)...text.index(text.startIndex, offsetBy: 10), with: "T")
    }
    // Seconds' fractions never matter for a spoken time, and an hour-only
    // offset ("+05") is written out ("+05:00") so one parser reads them all.
    text = text.replacingOccurrences(of: #"(:\d{2})\.\d+"#, with: "$1", options: .regularExpression)
    text = text.replacingOccurrences(of: #"([+-]\d{2})$"#, with: "$1:00", options: .regularExpression)
    let iso = ISO8601DateFormatter()
    iso.formatOptions = [.withInternetDateTime]
    if let date = iso.date(from: text) { return date }
    let local = DateFormatter()
    local.locale = Locale(identifier: "en_US_POSIX")
    local.timeZone = zone
    for format in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
        local.dateFormat = format
        if let date = local.date(from: text) { return date }
    }
    return nil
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
    static var authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication
    static var title: LocalizedStringResource = "What's on today's barn list"
    static var description = IntentDescription("Reads the whole barn's tasks for today, as the Today page shows them: overdue, due now and coming up.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let json = try await VoiceAPI.current().send("GET", "/tasks/today")
            let groups = (json as? [String: Any])?["groups"] as? [String: [[String: Any]]] ?? [:]
            func titles(_ key: String) -> [String] { (groups[key] ?? []).compactMap { $0["title"] as? String } }
            let overdue = titles("overdue_critical"), now = titles("due_now"), soon = titles("upcoming_next_4h")
            let later = (groups["later_today"] ?? []).count
            if overdue.isEmpty && now.isEmpty && soon.isEmpty && later == 0 {
                return speak("Nothing is left on today's barn list.")
            }
            var parts: [String] = []
            if !overdue.isEmpty { parts.append("\(overdue.count) overdue: \(voiceList(overdue))") }
            if !now.isEmpty { parts.append("\(now.count) due now: \(voiceList(now))") }
            if !soon.isEmpty { parts.append("\(soon.count) in the next four hours") }
            if later > 0 { parts.append("\(later) later today") }
            return speak("Today's barn list: " + parts.joined(separator: ". ") + ".")
        } catch {
            return speak(spoken(error))
        }
    }
}

@available(iOS 16.0, *)
struct HorseTasksIntent: AppIntent {
    static var authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication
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
    static var authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication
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
            // Where the horse is now beats where it is planned to go.
            guard let place = locations.first(where: { $0["planned"] as? Bool != true }) ?? locations.first else {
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
    static var authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication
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
    static var authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication
    static var title: LocalizedStringResource = "What lessons do I have today"
    static var description = IntentDescription("Reads today's lesson times that you teach, and how many others you can see.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let api = try VoiceAPI.current()
            // The barn's day, as the server groups it; the phone's zone if unknown.
            let today = try? await api.send("GET", "/tasks/today")
            let zone = ((today as? [String: Any])?["timezone"] as? String).flatMap(TimeZone.init(identifier:)) ?? .current
            let json = try await api.send("GET", "/lessons")
            let rows = (json as? [[String: Any]]) ?? ((json as? [String: Any])?["lessons"] as? [[String: Any]]) ?? []
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = zone
            let me = api.session.userId
            let day = DateFormatter()
            day.locale = Locale(identifier: "en_US_POSIX")
            day.timeZone = zone
            day.dateFormat = "yyyy-MM-dd"
            let todayKey = day.string(from: Date())
            var mine: [Date] = [], others = 0, unreadable = 0
            for row in rows {
                // The same rows the server treats as no longer scheduled.
                if row["cancelled"] as? Bool == true || row["completed"] as? Bool == true
                    || ["cancelled", "completed"].contains(row["status"] as? String ?? "") { continue }
                guard let raw = row["start_time"] as? String else { continue }
                guard let start = voiceLessonDate(raw, zone: zone) else {
                    if raw.hasPrefix(todayKey) { unreadable += 1 }  // only today's are worth mentioning
                    continue
                }
                guard calendar.isDateInToday(start) else { continue }
                let teacher = [row["trainer_user_id"], row["trainer_id"]].compactMap { $0 as? String }
                if teacher.contains(me) { mine.append(start) } else { others += 1 }
            }
            let fmt = DateFormatter()
            fmt.timeStyle = .short
            fmt.dateStyle = .none
            fmt.timeZone = zone
            var parts: [String] = []
            if !mine.isEmpty {
                parts.append("You have \(mine.count) today: \(voiceList(mine.sorted().map { fmt.string(from: $0) }, limit: 5)).")
            } else if unreadable == 0 {
                parts.append(others > 0 ? "You aren't the trainer on any lesson today." : "You have no lessons today.")
            }
            // A trainer also sees lessons they cover; a manager sees the barn's.
            if others > 0 { parts.append("\(others) more on the schedule you can see today.") }
            if unreadable > 0 { parts.append("I couldn't read the time of \(unreadable) today; check the app.") }
            let text = parts.joined(separator: " ")
            return speak(text)
        } catch {
            return speak(spoken(error))
        }
    }
}
