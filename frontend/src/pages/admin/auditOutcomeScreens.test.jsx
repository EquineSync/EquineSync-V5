import React from "react";
import { render, screen, within } from "@testing-library/react";
import AdminActivityFeed from "./AdminActivityFeed";
import AdminAuditLogs from "./AdminAuditLogs";
import UserStatusBadge, { TONE } from "./UserStatusBadge";
import { contrastOnPages } from "./adminContrast.testutil";
import { api } from "../../lib/api";

// Reading an outcome at any width. Jest cannot measure layout, so these hold the classes that control it;
// what the page does with them was looked at in a browser at 375, 768 and 1280 px.
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (v) => new Date(v) }));

const LONG = "admin.billing.barn_credit.application_given_back.intent";
const logRow = (admin_ref, outcome) => ({
  admin_ref, action: LONG, outcome, ts: "2026-12-13T07:00:00Z", actor_email: "admin@example.test", resource: { kind: "user" },
});

describe("the status badge", () => {
  it.each(Object.keys(TONE))("the %s tone's words meet the contrast rule on a card and on the page", (tone) => {
    expect(contrastOnPages(TONE[tone])).toBeGreaterThanOrEqual(4.5);
  });

  it.each([["refused", "status", "muted"], ["pending", "status", "pending"], ["super_admin", "platform", "platform"]])(
    "draws %s (%s) in the %s tone measured above", (value, kind, tone) => {
      const { container } = render(<UserStatusBadge value={value} kind={kind} />);
      expect(container.firstChild).toHaveClass(...TONE[tone].split(" "));
      expect(container.firstChild.className).not.toMatch(/opacity-/);
      expect(container.firstChild.className.match(/text-equinesync-/g)).toHaveLength(1);
    });
});

it("the feed's action name can break anywhere and is never wider than its row", () => {
  render(<AdminActivityFeed loading={false} error={null} items={[{ id: "r1", action: LONG, outcome: "intent", metadata: { a: 1 } }]} />);
  const name = screen.getByTestId(`admin-activity-action-${LONG}`);
  expect(name).toHaveTextContent(LONG);
  expect(name).toHaveClass("max-w-full", "[overflow-wrap:anywhere]");
  expect(name.className).not.toMatch(/whitespace-nowrap|truncate/);
});

describe("the audit log table", () => {
  const open = async (...items) => {
    api.get.mockResolvedValue({ data: { items, total: items.length, next_cursor: null } });
    render(<AdminAuditLogs />);
    return screen.findByTestId("admin-audit-logs-table");
  };

  it("shows each outcome under the action on a narrow screen and in its column from xl up, never both", async () => {
    await open(logRow("al_1", "not_found"));
    const badges = within(screen.getByTestId("admin-audit-logs-row-al_1")).getAllByText("not found");
    expect(badges).toHaveLength(2);
    const [narrow, column] = badges.map((b) => b.parentElement);
    expect(narrow.parentElement).toHaveTextContent(LONG);
    // display:none takes a copy out of what a screen reader hears, so the two must never be drawn at one width.
    expect(narrow).toHaveClass("xl:hidden");
    expect(narrow).not.toHaveClass("hidden");
    expect(column.tagName).toBe("TD");
    expect(column).toHaveClass("hidden", "xl:table-cell");
    [narrow, column].forEach((el) => expect(el).toHaveClass("whitespace-nowrap"));
  });

  it("says nothing under the action for a row with no outcome", async () => {
    await open(logRow("al_2", undefined));
    const cell = within(screen.getByTestId("admin-audit-logs-row-al_2")).getByText(LONG).closest("td");
    expect(cell).toHaveTextContent(new RegExp(`^${LONG.replace(/\./g, "\\.")}$`));
  });

  it("scrolls sideways inside its card, so no column is out of reach", async () => {
    const table = await open(logRow("al_1", "refused"));
    expect(table.parentElement).toHaveClass("overflow-x-auto");
    expect(table.parentElement).not.toContainElement(screen.getByTestId("admin-audit-logs-pagination"));
  });
});
