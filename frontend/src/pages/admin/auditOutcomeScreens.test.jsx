import React from "react";
import { render, screen, within } from "@testing-library/react";
import AdminActivityFeed from "./AdminActivityFeed";
import AdminAuditLogs from "./AdminAuditLogs";
import UserStatusBadge, { TONE } from "./UserStatusBadge";
import { contrastOnPages } from "./adminContrast.test.fixture";
import { api } from "../../lib/api";

// Reading an outcome at any width. Jest cannot measure layout, so these hold the classes that control it;
// what the page does with them was looked at in a browser at 375, 768 and 1280 px.
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (v) => new Date(v) }));

const LONG = "admin.billing.barn_credit.application_given_back.intent";
const logRow = (admin_ref, outcome) => ({
  admin_ref, action: LONG, outcome, ts: "2026-12-13T07:00:00Z", actor_email: "admin@example.test", resource: { kind: "user" },
});

// One value drawn in each tone. A new tone needs one here, so it is measured too.
const DRAWN = { active: ["active"], pending: ["pending"], rejected: ["rejected"], suspended: ["suspended"],
  platform: ["super_admin", "platform"], muted: ["refused"] };

describe("the status badge", () => {
  it.each(Object.keys(TONE))("the %s tone's words meet the contrast rule on a card and on the page", (tone) => {
    const [value, kind] = DRAWN[tone];
    const { container } = render(<UserStatusBadge value={value} kind={kind} />);
    expect(container.firstChild).toHaveClass(...TONE[tone].split(" "));
    expect(contrastOnPages(container.firstChild.className)).toBeGreaterThanOrEqual(4.5);
  });

  it.each([["fade", "opacity-50"], ["second colour", "text-equinesync-graphite/30"], ["plain colour", "text-white"], ["forced colour", "!text-white"], ["second background", "bg-white"]])(
    "the measure refuses a %s instead of passing it", (_, extra) => {
      expect(() => contrastOnPages(`${TONE.active} ${extra}`)).toThrow("cannot measure");
    });
});

it("the feed's action name can break anywhere and is never wider than its row", () => {
  render(<AdminActivityFeed loading={false} error={null} items={[{ id: "r1", action: LONG, outcome: "intent", metadata: { a: 1 } }]} />);
  const name = screen.getByTestId(`admin-activity-action-${LONG}`);
  expect(name).toHaveTextContent(LONG);
  expect(name).toHaveClass("max-w-full", "[overflow-wrap:anywhere]");
  expect(name.className).not.toMatch(/whitespace-nowrap|truncate/);
  // The column holding the name may shrink, or a long address on the next line pushes "Details" off the card.
  expect(screen.getByTestId("admin-activity-toggle-r1").previousElementSibling).toHaveClass("min-w-0");
});

describe("the audit log table", () => {
  const open = async (...items) => {
    api.get.mockResolvedValue({ data: { items, total: items.length, next_cursor: null } });
    render(<AdminAuditLogs />);
    return screen.findByTestId("admin-audit-logs-table");
  };

  // The display, visibility, sr-only and opacity classes, at any width.
  const drawn = (el) => el.className.split(/\s+/).filter((name) => /(^|:)!?(hidden|visible|invisible|collapse|contents|inline|flow-root|list-item|(not-)?sr-only|(inline-)?(block|flex|grid|table)|table-[a-z-]+|opacity-\S+)$/.test(name));

  it("shows each outcome under the action on a narrow screen and in its column from xl up, never both", async () => {
    await open(logRow("al_1", "not_found"));
    const badges = within(screen.getByTestId("admin-audit-logs-row-al_1")).getAllByText("not found");
    expect(badges).toHaveLength(2);
    const [narrow, column] = badges.map((b) => b.parentElement);
    expect(narrow.parentElement).toHaveTextContent(LONG);
    // display:none takes a copy out of what a screen reader hears, so the two must never be drawn at one width.
    expect(drawn(narrow)).toEqual(["xl:hidden"]);
    expect(column.tagName).toBe("TD");
    expect(drawn(column)).toEqual(["hidden", "xl:table-cell"]);
    expect(drawn(screen.getByText("Outcome", { selector: "th" }))).toEqual(["hidden", "xl:table-cell"]);
    badges.forEach((b) => expect(b.closest("[aria-hidden]")).toBeNull());
    expect(narrow).toHaveTextContent(/^Outcome: not found$/);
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
    // A keyboard scrolls it only if it takes focus, and then it needs a name.
    expect(screen.getByRole("region", { name: "Audit log table" })).toBe(table.parentElement);
    expect(table.parentElement).toHaveAttribute("tabindex", "0");
    // The card cuts off anything outside it, so the focus outline is drawn inside.
    expect(table.parentElement).toHaveClass("focus-visible:outline-2", "focus-visible:-outline-offset-2");
    expect(table.parentElement).not.toContainElement(screen.getByTestId("admin-audit-logs-pagination"));
  });
});
