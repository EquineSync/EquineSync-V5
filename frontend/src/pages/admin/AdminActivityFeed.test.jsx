import React from "react";
import { render, screen } from "@testing-library/react";
import AdminActivityFeed from "./AdminActivityFeed";

// Since the feed keeps reads that were not served, a row from an Assist lookup that found no
// such record arrives with outcome "not_found" and status 404. It must not look like a read that
// was served, which shows no label.
const row = (id, action, outcome, status_code) => ({
  id, action, outcome, status_code, ts: "2026-12-13T07:00:00Z", actor_email: "admin@example.test",
});

describe("AdminActivityFeed outcome labels", () => {
  it("labels a refusal, a missing record and a failure, and leaves a success unlabelled", () => {
    render(
      <AdminActivityFeed
        loading={false}
        error={null}
        items={[
          row("r1", "admin.assist.read.facility", "denied", 403),
          row("r2", "admin.assist.read.account", "not_found", 404),
          row("r3", "admin.users.suspend", "failure", 500),
          row("r4", "admin.users.suspend", "success", 200),
          row("r6", "admin.users.suspend", "failure", 404),
        ]}
      />,
    );
    const label = (id) => screen.getByTestId(`admin-activity-row-${id}`).querySelector("[data-tone]");
    expect(label("r1")).toHaveTextContent("Denied");
    expect(label("r2")).toHaveTextContent("Not found");
    expect(label("r2")).toHaveAttribute("data-tone", "not-found");
    expect(label("r3")).toHaveTextContent("Failure");
    expect(label("r4")).toBeNull();
    expect(label("r6")).toHaveTextContent("Failure");   // a failure keeps its word, whatever its status
  });

  it("labels a 404 with no outcome as not found", () => {
    render(<AdminActivityFeed loading={false} error={null} items={[row("r5", "admin.x", undefined, 404)]} />);
    expect(screen.getByTestId("admin-activity-row-r5").querySelector("[data-tone]")).toHaveTextContent("Not found");
  });
});
