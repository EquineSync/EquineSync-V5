import AppIntents
import Foundation

/// A horse in the barn the person is working in. Siri resolves spoken names
/// against the barn nickname first, then the registered name, and asks which
/// one when more than one matches.
@available(iOS 16.0, *)
struct HorseEntity: AppEntity {
    static var typeDisplayRepresentation: TypeDisplayRepresentation = "Horse"
    static var defaultQuery = HorseQuery()

    let id: String
    let name: String
    let registeredName: String?

    var displayRepresentation: DisplayRepresentation {
        if let registered = registeredName, registered != name {
            return DisplayRepresentation(title: "\(name)", subtitle: "\(registered)")
        }
        return DisplayRepresentation(title: "\(name)")
    }

    static func from(_ row: [String: Any]) -> HorseEntity? {
        guard let id = row["id"] as? String else { return nil }
        let registered = (row["name"] as? String)?.trimmingCharacters(in: .whitespaces)
        let nickname = (row["barn_name"] as? String)?.trimmingCharacters(in: .whitespaces)
        let spoken = (nickname?.isEmpty == false ? nickname : registered) ?? "Horse"
        return HorseEntity(id: id, name: spoken, registeredName: registered)
    }
}

@available(iOS 16.0, *)
struct HorseQuery: EntityStringQuery {
    private func all() async throws -> [HorseEntity] {
        let json = try await VoiceAPI.current().send("GET", "/horses")
        let rows = (json as? [[String: Any]]) ?? ((json as? [String: Any])?["horses"] as? [[String: Any]]) ?? []
        return rows.compactMap(HorseEntity.from)
    }

    func entities(for identifiers: [String]) async throws -> [HorseEntity] {
        let wanted = Set(identifiers)
        return try await all().filter { wanted.contains($0.id) }
    }

    func entities(matching string: String) async throws -> [HorseEntity] {
        let needle = string.trimmingCharacters(in: .whitespaces).lowercased()
        return try await all().filter {
            $0.name.lowercased().contains(needle) || ($0.registeredName?.lowercased().contains(needle) ?? false)
        }
    }

    func suggestedEntities() async throws -> [HorseEntity] {
        Array(try await all().prefix(50))
    }
}
