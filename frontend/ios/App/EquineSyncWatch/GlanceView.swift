import SwiftUI

/// Today at a glance: overdue and due-now counts, the next task, and open horse
/// alerts for barn management. "Seen" records that this person saw the next
/// task on the watch; it never marks anything done.
struct GlanceView: View {
    @State private var glance: [String: Any] = [:]
    @State private var message = "Loading..."
    @State private var seenTaskId: String?
    @State private var busy = false
    @State private var notice: String?

    private var next: [String: Any]? { glance["next"] as? [String: Any] }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                if glance.isEmpty {
                    Text(message).font(.footnote)
                } else {
                    Text("Overdue: \(glance["overdue"] as? Int ?? 0)")
                    Text("Due now: \(glance["due_now"] as? Int ?? 0)")
                    if let alerts = glance["alerts_open"] as? Int { Text("Open horse alerts: \(alerts)") }
                    if let next, let id = next["id"] as? String {
                        Divider()
                        Text("Next").font(.caption).foregroundStyle(.secondary)
                        Text(next["title"] as? String ?? "Task").font(.headline)
                        if seenTaskId == id {
                            Text("Seen. Mark it done on your iPhone.").font(.footnote).foregroundStyle(.secondary)
                        } else {
                            Button("Seen") { Task { await acknowledge(id) } }.disabled(busy)
                        }
                        if let notice { Text(notice).font(.footnote).foregroundStyle(.orange) }
                    }
                }
                Button("Refresh") { Task { await refresh() } }.disabled(busy)
            }
        }
        .task {
            PhoneLink.shared.activate()
            await refresh()
        }
    }

    private func refresh() async {
        busy = true
        defer { busy = false }
        do {
            glance = try await PhoneLink.shared.ask(["op": "glance"])
        } catch {
            glance = [:]
            message = (error as? PhoneLink.Failure)?.description ?? "EquineSync couldn't answer. Use your iPhone."
        }
    }

    private func acknowledge(_ taskId: String) async {
        busy = true
        defer { busy = false }
        // One id per tap: a resend of the same tap is the same acknowledgement.
        let request = "watch-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        notice = nil
        do {
            _ = try await PhoneLink.shared.ask(["op": "ack", "target_kind": "task", "target_id": taskId, "request_id": request])
            seenTaskId = taskId
        } catch {
            notice = (error as? PhoneLink.Failure)?.description ?? "Not recorded. Use your iPhone."
        }
    }
}
