import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import AdminActivityFeed from "./AdminActivityFeed";
import AdminAuditLogs from "./AdminAuditLogs";
import AdminFacilityDrawer from "./AdminFacilityDrawer";
import AdminSubscriptionDrawer from "./AdminSubscriptionDrawer";
import AdminSupportDrawer from "./AdminSupportDrawer";
import UserDetailDrawer from "./UserDetailDrawer";
import UserStatusBadge from "./UserStatusBadge";
import { api } from "../../lib/api";
import tailwind from "../../../tailwind.config.js";

// An action that was refused, failed, or may not have finished must not read like one that worked.
// core/audit.py stores "refused", "failed" and "uncertain", and an "<action>.intent" row with outcome
// "intent" before the action runs; other rows say "failure". The word shown is the audit log page's.
const mockUser = { id: "operator", barn_id: "hq", role: "horse_owner", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn() },
  API: "http://api.test/api", tokens: { getAccess: () => "t" }, activeBarn: { get: () => null },
  fmtDate: (v) => v || "—", fmtDateTime: (v) => v || "—", parseDate: (v) => new Date(v),
}));
// The editors keep an encrypted draft; jsdom has no Web Crypto, and no draft is written here.
jest.mock("../../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: () => ({ preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true }),
}));

const row = (outcome, status_code, action = "admin.user.suspend") => ({
  id: action, action, outcome, status_code, ts: "2026-12-13T07:00:00Z", actor_email: "admin@example.test",
});
const label = (el) => el.querySelector("[data-tone]");
const word = (el) => el.textContent.trim().toLowerCase();

const inFeed = async (...items) => {
  render(<AdminActivityFeed loading={false} error={null} items={items} />);
  return items.map((i) => screen.getByTestId(`admin-activity-row-${i.id}`));
};
const inDrawer = (element, url, testid, body) => async (...items) => {
  // The drawers' reads do not send status_code.
  const sent = items.map((item) => { const copy = { ...item }; delete copy.status_code; return copy; });
  api.get.mockImplementation((asked) => (String(asked) === url
    ? Promise.resolve({ data: body(sent) })
    : Promise.reject(new Error(`not served here: ${asked}`))));
  render(<MemoryRouter>{element}</MemoryRouter>);
  return within(await screen.findByTestId(testid)).findAllByRole("listitem");
};
const noop = () => {};
const LISTS = [
  ["activity feed", inFeed],
  ["user drawer", inDrawer(<UserDetailDrawer open userId="person-1" onClose={noop} onAction={noop} />,
    "/admin/portal/users/person-1", "admin-user-drawer-audit", (recent_audit) => ({ recent_audit,
      capabilities: { users_write: true },
      user: { id: "person-1", full_name: "Person One", role: "horse_owner", role_status: "active", account_status: "active" } }))],
  ["facility drawer", inDrawer(<AdminFacilityDrawer open barnId="barn-1" onClose={noop} />,
    "/admin/portal/facilities/barn-1", "admin-facility-drawer-audit",
    (recent_activity) => ({ recent_activity, barn: { id: "barn-1", name: "Barn One" } }))],
  ["subscription drawer", inDrawer(<AdminSubscriptionDrawer open adminRef="sub-1" onClose={noop} />,
    "/admin/portal/subscriptions/sub-1", "admin-subscription-drawer-audit",
    (recent_activity) => ({ recent_activity, subscription: { admin_ref: "sub-1", status: "active" } }))],
  ["support drawer", inDrawer(<AdminSupportDrawer open ticketRef="t-1" onClose={noop} />,
    "/admin/portal/support/t-1", "admin-support-drawer-audit",
    (recent_activity) => ({ recent_activity, ticket: { admin_ref: "t-1", subject: "Help", status: "open" } }))],
];
const onLogPage = (outcome) => {
  const { container, unmount } = render(<UserStatusBadge value={outcome} />);
  const shown = word(container);
  unmount();
  return shown;
};

beforeEach(() => jest.clearAllMocks());

describe.each(LISTS)("%s", (_name, show) => {
  it.each([
    ["refused", 409], ["refused", 403], ["refused", 404], ["failed", null], ["failed", 404], ["uncertain", 502],
    ["uncertain", 403], ["failure", 500], ["denied", 403], ["not_found", 404], ["pending", 202], ["partial", 200],
  ])("says %s (status %s) in the audit log page's word", async (outcome, status) => {
    const expected = onLogPage(outcome);
    const [shown] = await show(row(outcome, status));
    expect(label(shown)).not.toBeNull();
    expect(word(label(shown))).toBe(expected);
  });

  it("marks a lone row written before the action ran as intent", async () => {
    const [shown] = await show(row("intent", null, "admin.user.suspend.intent"));
    expect(label(shown)).not.toBeNull();
    expect(word(label(shown))).toBe("intent");
  });

  it("an action that worked reads intent, then its result with no label", async () => {
    const [result, before] = await show(row("success", 200), row("intent", null, "admin.user.suspend.intent"));
    expect(label(result)).toBeNull();
    expect(label(before)).not.toBeNull();
    expect(word(label(before))).toBe("intent");
  });

  it("adds no label to a row with no outcome and no status", async () => {
    expect(label((await show(row(undefined, undefined)))[0])).toBeNull();
  });
});

it.each([[403, "Denied"], [404, "Not found"]])("the feed keeps its word for an old row with only a status (%s)", async (status, text) => {
  const el = label((await inFeed(row(undefined, status)))[0]);
  expect(el).not.toBeNull();
  expect(el).toHaveTextContent(text);
});

it.each([[403], [404]])("the feed trusts a stored success over its status (%s)", async (status) => {
  expect(label((await inFeed(row("success", status)))[0])).toBeNull();
});

it("a denied row stands out from the other labels, as it did before", async () => {
  const [denied, refused, failed] = (await inFeed(row("denied", 403, "a"), row("refused", 403, "b"), row("failed", null, "c"))).map(label);
  expect(denied).toHaveClass("bg-equinesync-slate");
  expect(refused).not.toHaveClass("bg-equinesync-slate");
  expect(failed).not.toHaveClass("bg-equinesync-slate");
});

// The colours the label's own classes name, read from the Tailwind theme.
const palette = tailwind.theme.extend.colors.equinesync;
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const luminance = (c) => c.map((v) => v / 255)
  .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
const colour = (el, kind, under) => {
  const [, name, alpha] = el.className.match(new RegExp(`(?:^|\\s)${kind}-equinesync-([a-z]+)(?:/(\\d+))?(?=\\s|$)`));
  const part = alpha === undefined ? 1 : Number(alpha) / 100;
  return rgb(palette[name]).map((v, i) => v * part + under[i] * (1 - part));
};
it.each([["denied"], ["refused"], ["failed"], ["uncertain"], ["failure"], ["intent"], ["pending"], ["not_found"]])("the %s label's words can be read aloud and meet the contrast rule", async (outcome) => {
  const el = label((await inFeed(row(outcome, null)))[0]);
  expect(el).not.toBeNull();
  expect(el.closest("[aria-hidden]")).toBeNull();
  expect(el.className).not.toMatch(/opacity-/);
  for (const page of [[255, 255, 255], rgb(palette.frost)]) {
    const back = colour(el, "bg", page);
    const [light, dark] = [luminance(colour(el, "text", back)), luminance(back)].sort((a, b) => b - a);
    expect((light + 0.05) / (dark + 0.05)).toBeGreaterThanOrEqual(4.5);
  }
});

describe("the audit log page's outcome filter", () => {
  const open = async () => {
    api.get.mockResolvedValue({ data: { items: [{ ...row("refused", 403), admin_ref: "al_1" }], total: 1, next_cursor: null } });
    render(<MemoryRouter><AdminAuditLogs /></MemoryRouter>);
    await screen.findByTestId("admin-audit-logs-row-al_1");
    return screen.getByTestId("admin-audit-logs-outcome-filter");
  };

  it("offers the outcomes the server stores, in the words the rows show", async () => {
    const select = await open();
    const offered = [...select.options].map((o) => [o.value, o.textContent]);
    expect(offered.map(([value]) => value)).toEqual(
      ["", "success", "denied", "refused", "failed", "uncertain", "pending", "intent", "failure", "not_found"]);
    expect(offered[0][1]).toBe("Any outcome");
    offered.slice(1).forEach(([value, text]) => expect(text).toBe(onLogPage(value)));
  });

  it.each([["refused"], ["not_found"]])("asks the server for the stored value %s", async (value) => {
    const select = await open();
    fireEvent.change(select, { target: { value } });
    await waitFor(() => expect(String(api.get.mock.calls.at(-1)[0])).toMatch(new RegExp(`[?&]outcome=${value}(&|$)`)));
  });

  it("shows a refused row as refused, whatever its status", async () => {
    await open();
    expect(screen.getByTestId("admin-audit-logs-row-al_1")).toHaveTextContent("refused");
  });
});
