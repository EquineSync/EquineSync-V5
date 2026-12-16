import React from "react";
import { render, screen, within } from "@testing-library/react";
import AdminActivityFeed from "./AdminActivityFeed";
import UserDetailDrawer from "./UserDetailDrawer";
import UserStatusBadge from "./UserStatusBadge";
import { api } from "../../lib/api";

// An action that was refused, failed, or may not have finished must not read like one that worked.
// core/audit.py stores "refused", "failed" and "uncertain", and an "<action>.intent" row with outcome
// "intent" before the action runs; older rows say "failure". The word shown is the audit log page's.
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (v) => v || "—",
  parseDate: (v) => new Date(v),
}));
const mockUser = { id: "operator", barn_id: "hq", role: "horse_owner", platform_role: "super_admin" };

const row = (outcome, status_code, action = "admin.user.suspend") => ({
  id: "row-1", action, outcome, status_code, ts: "2026-12-13T07:00:00Z", actor_email: "admin@example.test",
});
const word = (el) => el.textContent.trim().toLowerCase();

const inFeed = async (item) => {
  render(<AdminActivityFeed loading={false} error={null} items={[item]} />);
  return screen.getByTestId("admin-activity-row-row-1");
};
const inDrawer = async (item) => {
  // The drawer's read does not send status_code.
  const sent = { ...item };
  delete sent.status_code;
  api.get.mockResolvedValue({ data: {
    capabilities: { users_write: true },
    user: { id: "person-1", full_name: "Person One", role: "horse_owner", role_status: "active", account_status: "active" },
    recent_audit: [sent],
  } });
  render(<UserDetailDrawer open userId="person-1" onClose={jest.fn()} onAction={jest.fn()} />);
  return within(await screen.findByTestId("admin-user-drawer-audit")).findByRole("listitem");
};
const onLogPage = (outcome) => {
  const { container, unmount } = render(<UserStatusBadge value={outcome} />);
  const shown = word(container);
  unmount();
  return shown;
};

beforeEach(() => jest.clearAllMocks());

describe.each([["activity feed", inFeed], ["user drawer", inDrawer]])("%s", (_name, show) => {
  it.each([
    ["refused", 409], ["refused", 403], ["refused", 404], ["failed", null], ["failed", 404], ["uncertain", 502],
    ["uncertain", 403], ["failure", 500], ["denied", 403], ["not_found", 404], ["partial", 200],
  ])("says %s (status %s) in the audit log page's word", async (outcome, status) => {
    const expected = onLogPage(outcome);
    const label = (await show(row(outcome, status))).querySelector("[data-tone]");
    expect(label).not.toBeNull();
    expect(word(label)).toBe(expected);
  });

  it("marks a row written before the action ran, so it does not read as done", async () => {
    const expected = onLogPage("intent");
    const label = (await show(row("intent", null, "admin.user.suspend.intent"))).querySelector("[data-tone]");
    expect(label).not.toBeNull();
    expect(word(label)).toBe(expected);
  });

  it.each([["success"], [undefined]])("adds no label to a row with outcome %s", async (outcome) => {
    expect((await show(row(outcome, 200))).querySelector("[data-tone]")).toBeNull();
  });
});

it("the feed falls back to the status only for a row with no outcome", async () => {
  expect(word((await inFeed(row(undefined, 403))).querySelector("[data-tone]"))).toBe("denied");
});
