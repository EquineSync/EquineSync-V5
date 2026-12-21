// The admin lists by keyboard: Tab reaches a button in each row, its name says which record, and Enter opens it.
// Focus then goes to the title of the panel that opened, and back to the row when the panel closes.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
  return { useOperationalContext: () => Object.assign(mockContext, { user: mockUser }) };
});
// Stands in for the dialog on top of a user's panel: its own form is not what is tested here. Like the real one it
// is a modal AdminDialog, so the panel under it can't be reached while it is open.
jest.mock("./ConfirmActionModal", () => {
  const { default: AdminDialog, AdminDialogTitle } = jest.requireActual("./AdminDialog");
  return ({ open, onCancel, onConfirm }) => (open ? (
    <AdminDialog onClose={onCancel}>
      <AdminDialogTitle>Confirm</AdminDialogTitle>
      <button onClick={onCancel}>Cancel action</button><button onClick={onConfirm}>Confirm action</button>
    </AdminDialog>) : null);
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
  ["audit-logs", <AdminAuditLogs />, refs({ action: "admin.user.read", actor_email: "a@example.com", resource: { kind: "user" } })
    .map((r, i) => ({ ...r, ts: `2026-08-15T12:00:0${i}Z` })), /^admin\.user\.read, a@example\.com, user, Aug \d+, 2026, .*:01/, "/admin/portal/audit-logs/ref-b"],
];

// The list answers. A record's own read stays open, unless `record` is what it answers.
const show = async (page, items, record = null) => {
  api.get.mockReset();
  const list = { items, total: items.length, next_cursor: null };
  api.get.mockImplementation((url) => (/\/(id|ref)-[ab]/.test(url)
    ? (record ? Promise.resolve({ data: record }) : new Promise(() => {})) : Promise.resolve({ data: { ...list } })));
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

  it("goes to the title of the panel that opens, and back to the row when the panel closes", async () => {
    await show(page, items);
    // The phone cards are not drawn beside the table, and jsdom cannot tell: turned off, they take no focus here either.
    document.querySelectorAll("[data-admin-record]").forEach((el) => { if (!el.closest("table")) el.disabled = true; });
    const button = within(rowB(list, items)).getByRole("button", { name });
    button.focus();
    await userEvent.keyboard("{Enter}");
    expect(document.activeElement).toHaveTextContent(/^(id|ref)-b$/);
    expect(document.activeElement).toHaveAttribute("tabindex", "-1");
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expect(button).toHaveFocus();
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

// Words inside a button cannot be picked out with a mouse, so what the list shows there is also plain text in the panel.
it.each([
  ["users", "b@example.com", { user: people[1] }],
  ["approvals", "b@example.com", { user: people[1] }],
  ["subscriptions", "ref-b", { subscription: { status: "active" }, facility: { id: "barn-1", name: "Example Barn" } }],
  ["support", "ref-b", { ticket: { subject: "Feed chart", status: "open" } }],
  ["facilities", "id-b", { barn: { id: "id-b", name: "Example Barn" }, usage: {} }],
  ["horses", "id-b", { horse: { id: "id-b", name: "Biscuit" }, ledger_summary: {} }],
  ["audit-logs", "a@example.com", { row: { action: "admin.user.read", actor_email: "a@example.com", ts: AT } }],
])("a record opened from the %s list shows %s as text that can be copied", async (list, value, record) => {
  const [, page, items] = LISTS.find(([name]) => name === list);
  await show(page, items, record);
  await userEvent.click(within(rowB(list, items)).getByRole("button"));
  const panel = within(screen.getByRole("button", { name: "Close" }).closest("aside"));
  // Not the title: that shows the id only until the record arrives.
  const shown = await panel.findByText((_, el) => !el.matches("[tabindex]") && [...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim() === value));
  expect(shown.closest("button")).toBeNull();
});

describe("focus and a record's panel", () => {
  const casey = { ...people[1], role_status: "pending_review", account_status: "active" };
  const openB = async (list, items) => {
    within(rowB(list, items)).getByRole("button").focus();
    await userEvent.keyboard("{Enter}");
  };

  it("stays on the title while the record's name takes the place of its id", async () => {
    await show(<AdminUsers />, people);
    let answer;
    api.get.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await openB("users", people);
    const title = document.activeElement;
    expect(title).toHaveTextContent(/^id-b$/);
    await act(async () => { answer({ data: { user: casey } }); });
    expect(title).toHaveTextContent(/^Casey Lane$/);
    expect(title).toHaveFocus();
  });

  it("goes to the table when the action took the row away", async () => {
    await show(<AdminApprovals />, people, { user: casey });
    await openB("approvals", people);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    api.get.mockResolvedValue({ data: { items: [people[0]] } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm action" }));
    expect(screen.queryByTestId("admin-approvals-row-id-b")).toBeNull();
    expect(screen.getByRole("region", { name: "Approvals table" })).toHaveFocus();
  });

  it("never scrolls the page as it moves, so a mouse user's place does not jump", async () => {
    await show(<AdminApprovals />, people, { user: casey });
    const button = within(rowB("approvals", people)).getByRole("button"), table = screen.getByRole("region");
    const moves = [], real = HTMLElement.prototype.focus;
    const spy = jest.spyOn(HTMLElement.prototype, "focus").mockImplementation(function focus(options) { moves.push([this, options]); real.call(this, options); });
    try {
      fireEvent.click(button);
      await act(async () => {});
      const title = document.activeElement;
      fireEvent.click(screen.getByRole("button", { name: "Approve" }));
      api.get.mockResolvedValue({ data: { items: [people[0]] } });
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Confirm action" })); });
      // Radix also puts focus back inside a window as it goes; every move, its own and ours, keeps the page still.
      expect(moves[0][0]).toBe(title);
      expect(moves.map(([, options]) => options)).toEqual(Array(moves.length).fill({ preventScroll: true }));
      expect(table).toHaveFocus();
    } finally { spy.mockRestore(); }
  });

  it("goes to the title again when the users page reopens the panel after an action, and then back to the row", async () => {
    await show(<AdminUsers />, people, { user: { ...casey, role_status: "active" } });
    await openB("users", people);
    const title = document.activeElement;
    await userEvent.click(screen.getByRole("button", { name: "Suspend" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm action" }));
    expect(title).not.toBeInTheDocument();
    expect(await within(screen.getByTestId("admin-user-drawer")).findByText("Casey Lane")).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(within(rowB("users", people)).getByRole("button")).toHaveFocus();
  });

  it("goes to the table when the row went while the panel was open", async () => {
    await show(<AdminUsers />, people);
    await openB("users", people);
    // The panel is modal, so the list under it is hidden from the tree until it closes. Its opener can no longer
    // take focus, and no other control opens the record.
    const opener = within(rowB("users", people)).getByRole("button", { hidden: true });
    opener.removeAttribute("data-admin-record");
    opener.disabled = true;
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByRole("region", { name: "Users table" })).toHaveFocus();
  });

  // The panel is modal: a control behind it can't take focus while it is open (AdminDialog.test.jsx has focus left
  // alone in a window that stays open when the one under it goes).
  it("can't be moved behind the open panel, and goes back to the row when the panel closes", async () => {
    await show(<AdminUsers />, people);
    await openB("users", people);
    const title = document.activeElement;
    screen.getAllByRole("textbox", { hidden: true })[0].focus();
    expect(title).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));   // a click that does not move focus itself
    expect(screen.queryByTestId("admin-user-drawer")).toBeNull();
    expect(within(rowB("users", people)).getByRole("button")).toHaveFocus();
  });

  it("does not go to the list when a dialog on top of the panel closes", async () => {
    await show(<AdminUsers />, people, { user: { ...casey, role_status: "active" } });
    await openB("users", people);
    await userEvent.click(screen.getByRole("button", { name: "Suspend" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel action" }));
    expect(screen.getByTestId("admin-user-drawer")).toBeInTheDocument();
    expect(screen.queryByText("Cancel action")).toBeNull();
    expect(screen.getByRole("region", { name: "Users table", hidden: true })).not.toContainElement(document.activeElement);
    expect(screen.getByRole("button", { name: "Suspend" })).toHaveFocus();
  });

  it.each([
    ["users", <AdminUsers />, people, { user: casey }, "User: Casey Lane"],
    ["facilities", <AdminFacilities />, LISTS[4][2], { barn: { id: "id-b", name: "Example Barn" } }, "Facility: Example Barn"],
  ])("the %s panel says the record's kind and name once, politely, when it loads", async (list, page, items, record, said) => {
    await show(page, items, record);
    await openB(list, items);
    const line = within(screen.getByTestId(list === "users" ? "admin-user-drawer" : "admin-facility-drawer")).getByRole("status");
    expect(line).toHaveAttribute("aria-live", "polite");
    await waitFor(() => expect(line).toHaveTextContent(new RegExp(`^${said}$`)));
    expect(document.activeElement).toHaveTextContent(said.split(": ")[1]);
  });

  it("goes back to the card a horse was opened from, where cards replace the table", async () => {
    await show(<AdminHorses />, LISTS[5][2]);
    const card = screen.getByTestId("admin-horses-card-id-b");
    card.focus();
    await userEvent.keyboard("{Enter}");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(card).toHaveFocus();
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
