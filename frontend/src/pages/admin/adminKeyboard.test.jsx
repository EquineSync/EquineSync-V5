// The admin lists by keyboard: Tab reaches a button in each row, its name says which record, and Enter opens it.
import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import AdminApprovals from "./AdminApprovals";
import AdminAuditLogs from "./AdminAuditLogs";
import AdminFacilities from "./AdminFacilities";
import AdminFeatures from "./AdminFeatures";
import AdminHorses from "./AdminHorses";
import AdminPlatformRoles from "./AdminPlatformRoles";
import AdminRowOpen from "./AdminRowOpen";
import AdminSubscriptions from "./AdminSubscriptions";
import AdminSupport from "./AdminSupport";
import AdminUsers from "./AdminUsers";
import { api } from "../../lib/api";

const mockUser = { id: "admin-1", role: "admin", platform_role: "super_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../hooks/useOperationalRecovery", () => {
  const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
  return { useOperationalContext: () => mockContext };
});
jest.mock("../../components/OperationalProofPanel", () => () => null);
jest.mock("../../components/QualityGatePanel", () => () => null);
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null },
  parseDate: (v) => new Date(v), fmtDate: (v) => String(v),
}));

// The support panel protects its drafts with this, and jsdom has none.
Object.defineProperty(globalThis, "crypto", { configurable: true, value: require("crypto").webcrypto });

const AT = "2026-08-15T12:00:00Z";
// Two records with the same words, so a name that does not tell them apart is found twice.
const people = ["a", "b"].map((k) => ({ id: `id-${k}`, full_name: "Casey Lane", email: `${k}@example.com`, role: "trainer", role_status: "pending" }));
const refs = (extra) => ["a", "b"].map((k) => ({ admin_ref: `ref-${k}`, ...extra }));
const ids = (extra) => ["a", "b"].map((k) => ({ id: `id-${k}`, ...extra }));
const LISTS = [
  ["users", <AdminUsers />, people, "Casey Lane b@example.com", "/admin/portal/users/id-b"],
  ["approvals", <AdminApprovals />, people, "Casey Lane b@example.com", "/admin/portal/users/id-b"],
  ["subscriptions", <AdminSubscriptions />, refs({ facility_name: "Example Barn" }), "Example Barn ref-b", "/admin/portal/subscriptions/ref-b"],
  ["support", <AdminSupport />, refs({ subject: "Feed chart" }), "Feed chart ref-b", "/admin/portal/support/ref-b"],
  ["facilities", <AdminFacilities />, ids({ name: "Example Barn" }), "Example Barn id-b", "/admin/portal/facilities/id-b"],
  ["horses", <AdminHorses />, ids({ name: "Biscuit" }), "Biscuit id-b", "/admin/portal/horses/id-b/ledger-summary"],
  ["audit-logs", <AdminAuditLogs />, refs({ action: "admin.user.suspend", ts: AT }).map((r, i) => ({ ...r, actor_email: people[i].email })),
    /^admin\.user\.suspend, b@example\.com, Aug \d+, 2026/, "/admin/portal/audit-logs/ref-b"],
];

// The list answers; a record's own read stays open, which is enough to see that it was asked for.
const show = async (page, items) => {
  api.get.mockReset();
  api.get.mockImplementation((url) => (/\/(id|ref)-[ab]/.test(url) ? new Promise(() => {}) : Promise.resolve({ data: { items, total: items.length, next_cursor: null } })));
  await act(async () => { render(<MemoryRouter>{page}</MemoryRouter>); });
};
const opened = () => api.get.mock.calls.map(([url]) => url).filter((url) => /\/(id|ref)-[ab]/.test(url));
const tabTo = async (user, el) => {
  for (let i = 0; i < 60 && document.activeElement !== el; i += 1) await user.tab();
  expect(el).toHaveFocus();
};
const rowB = (list, items) => screen.getByTestId(`admin-${list}-row-${items[1].id || items[1].admin_ref}`);

describe.each(LISTS)("the %s list", (list, page, items, name, address) => {
  it("is reached with Tab at a button named for its record, and Enter opens that record", async () => {
    await show(page, items);
    const button = within(rowB(list, items)).getByRole("button", { name });
    await tabTo(userEvent.setup(), button);
    expect(opened()).toEqual([]);
    await userEvent.keyboard("{Enter}");
    expect(opened()).toEqual([address]);
  });

  it("has one button for each row, and no two have the same name", async () => {
    await show(page, items);
    const buttons = screen.getAllByRole("row").flatMap((row) => within(row).queryAllByRole("button"));
    expect(buttons).toHaveLength(items.length);
    expect(within(rowB(list, items).closest("table")).getAllByRole("button", { name })).toHaveLength(1);
  });

  it("still opens with a click anywhere on the row", async () => {
    await show(page, items);
    await userEvent.click(within(rowB(list, items)).getAllByRole("cell").at(-1));
    expect(opened()).toEqual([address]);
  });
});

it("a row's button opens the record itself and does not also click the row", async () => {
  const open = jest.fn(), row = jest.fn();
  render(<div onClick={row}><AdminRowOpen onOpen={open}>Biscuit</AdminRowOpen></div>);
  await userEvent.click(screen.getByRole("button", { name: "Biscuit" }));
  expect(open).toHaveBeenCalledTimes(1);
  expect(row).not.toHaveBeenCalled();
});

it.each([
  ["Platform roles", <AdminPlatformRoles />, { count: 1, assignment_path: "script", items: [{ user_id: "u1", email: "a@example.com", platform_role: "super_admin", set_by: "(cli)" }] }],
  ["Features", <AdminFeatures />, { audit_rows_considered: 1, since: AT, audit_sample_cap: 10, features: [
    { feature: "horses", classification: "core", activity: 1, failures: 0, failure_share: 0, open_support_tickets: 0, signal: "healthy" }] }],
])("the %s table scrolls by keyboard inside its card", async (name, page, data) => {
  api.get.mockReset();
  api.get.mockResolvedValue({ data });
  await act(async () => { render(<MemoryRouter>{page}</MemoryRouter>); });
  const scroll = screen.getByRole("region", { name: `${name} table` });
  expect(scroll).toHaveClass("overflow-x-auto");
  expect(scroll.children).toHaveLength(1);
  expect(scroll.firstElementChild.tagName).toBe("TABLE");
  await tabTo(userEvent.setup(), scroll);
});
