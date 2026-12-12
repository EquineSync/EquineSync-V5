import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminAssist from "./AdminAssist";
import AdminSidebar from "./AdminSidebar";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import { api } from "../../lib/api";
import { toast } from "sonner";

// FF-42-R006 on the Assist screen. With IDENTITY_FEATURES=break_glass on, routes/admin_portal/assist.py refuses a horse's
// or a facility's records without the reader's own open grant for that barn (403, detail { code, message }), and marks an
// account view break_glass_limited. Off, neither answer exists, so the first block is the switched-off screen.
// Every answer below is in the shape the server sends it, except the three bodies in the group titled "not sent today"
// and the bodies in the group about what reaches a toast as text, which no Assist route sends today.

let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null, set: jest.fn() }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const SUPER = { id: "sa", platform_role: "super_admin" };
const PLATFORM = { id: "pa", platform_role: "platform_admin" };
const SUPPORT = { id: "su", platform_role: "support_admin" };
const NEEDS_GRANT = "This barn's records need an open emergency access grant for this barn.";
const YOURS = "A grant opens one barn's horse and facility records for you alone, on the sign-in that opened it, until it expires or you close it. "
  + "You can have one grant open at a time, whichever barn it is for. With it open, read that barn's records under Horse or Facility in Open a record; "
  + "an account lookup lists horses and invoices in brief either way. Open a grant, or close the one you have, in Emergency access.";
const NEEDS_GRANT_UNWORDED = "These records need an open emergency access grant.";
const NOT_YOURS = "Only a super admin can open emergency access, and a grant opens a barn's horse and facility records for that super admin alone.";
const HORSE_BARN = "A grant is opened for the horse's barn. An account lookup lists each of that account's horses with its barn id.";
const ASSIST = "/admin/portal/assist";
const draft = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() };

const refused = (status, detail, headers = {}) => ({ response: { status, headers, data: { detail } } });
const needsGrant = () => refused(403, { code: "break_glass_required", message: NEEDS_GRANT });
const horseView = { decision: "FD-2026-09-09-31", horse: { id: "h-1", name: "Juniper", barn_id: "barn-1", status: "active" },
  barn: { id: "barn-1", name: "Willow" }, owner: { id: "own-1", full_name: "Owner One" }, trainer: null,
  ledger: { horse_id: "h-1", sections: [] }, grants: [], custodian_removals: [], service_requests: [], includes_minor_data: false };
const facilityView = { decision: "FD-2026-09-09-31", facility: { id: "barn-1", name: "Willow" }, barn_admins: [], members: [], member_count: 0,
  horses: [{ id: "h-1", name: "Juniper", status: "active", primary_owner_id: "own-1" }], horse_count: 1, subscription: null,
  subscription_source: null, support_tickets_open: [], includes_minor_data: false, barn_admin_label: "Barn Admin" };
const accountView = { decision: "FD-2026-09-09-31", user: { id: "own-1", email: "owner@example.test", role: "horse_owner" }, barn: null, memberships: [],
  horses: { owned: [{ id: "h-1", name: "Juniper", barn_id: "barn-1", status: "active", medical_notes: "a note" }], followed: [] },
  grants: { held: [], issued: [] }, custodian_removals: [], invoices: [{ id: "pinv-1", barn_id: "barn-1", status: "sent", lines: [] }],
  support_tickets: [], notifications_count: 0, recent_audit: [], includes_minor_data: false, label: null };
// core/break_glass.limit_account_view: the same view with horses and invoices cut to their summary fields, and the mark.
const limitedAccountView = { ...accountView,
  horses: { owned: [{ id: "h-1", name: "Juniper", barn_id: "barn-1", status: "active" }], followed: [] },
  invoices: [{ id: "pinv-1", barn_id: "barn-1", status: "sent" }], break_glass_limited: true };

let reads;
const show = () => render(<MemoryRouter><AdminAssist /></MemoryRouter>);
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
const ask = (kind, id, reason = "Owner asked for help") => {
  fireEvent.change(screen.getByTestId("assist-kind"), { target: { value: kind } });
  fireEvent.change(screen.getByTestId("assist-target-id"), { target: { value: id } });
  fireEvent.change(screen.getByTestId("assist-reason"), { target: { value: reason } });
  fireEvent.click(screen.getByTestId("assist-open-submit"));
};
const asked = (path) => api.get.mock.calls.filter(([url]) => url === `${ASSIST}/${path}`);

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = SUPER;
  useProtectedDraft.mockImplementation(() => draft);
  reads = {};
  api.get.mockImplementation((url) => {
    const path = url.startsWith(`${ASSIST}/`) ? url.slice(ASSIST.length + 1) : null;
    if (path && reads[path]) return reads[path]();
    if (url === "/admin/break-glass/grants") return Promise.resolve({ data: { items: [], count: 0 } });   // read by the admin menu
    return Promise.resolve({ data: { items: [] } });
  });
});

describe("with emergency access switched off (no answer mentions it)", () => {
  test("the page says what it is for without promising that every record opens, and says nothing of emergency access", () => {
    show();
    const page = screen.getByTestId("admin-assist-page");
    expect(page).toHaveTextContent("Look up an account, a horse or a facility to help a user.");
    expect(page).not.toHaveTextContent(/reach any/i);
    expect(page).not.toHaveTextContent(/emergency/i);
    expect(api.get).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([
    ["horses", "h-1", horseView, "assist-horse"],
    ["facilities", "barn-1", facilityView, "assist-facility"],
    ["accounts", "own-1", accountView, "assist-account"],
  ])("%s: the record opens as before, with the reason in a header, and nothing mentions emergency access", async (kind, id, view, section) => {
    reads[`${kind}/${id}`] = () => Promise.resolve({ data: view });
    show();
    ask(kind, id);
    expect(await screen.findByTestId(section)).toBeInTheDocument();
    expect(asked(`${kind}/${id}`)).toHaveLength(1);
    expect(asked(`${kind}/${id}`)[0][1].headers).toEqual({ "X-Assist-Reason": "Owner%20asked%20for%20help" });
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([`${ASSIST}/${kind}/${id}`]);   // the read asked for, and no other
    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByTestId("admin-assist-page")).not.toHaveTextContent(/emergency/i);
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
    expect(screen.queryByTestId("assist-account-limited")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe.each([
  ["horses", "h-1", "Horse"],
  ["facilities", "barn-1", "Facility"],
])("a read of %s refused for want of a grant", (kind, id, label) => {
  beforeEach(() => { reads[`${kind}/${id}`] = () => Promise.reject(needsGrant()); });

  test("a super admin is told in the server's words, what a grant covers, and where to open one; it is not a toast", async () => {
    show();
    ask(kind, id);
    const alert = await screen.findByTestId("assist-emergency-needed");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent(`Not opened: ${label} · ${id}. ${NEEDS_GRANT}`);
    expect(screen.getByTestId("assist-emergency-yours")).toHaveTextContent(YOURS);
    expect(screen.getByTestId("assist-emergency-link")).toHaveAttribute("href", "/admin/portal/emergency-access");
    expect(screen.queryByTestId("assist-emergency-others")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });

  test.each([["a platform admin", PLATFORM], ["a support admin", SUPPORT]])(
    "%s is told that only a super admin can, and is offered no link to a screen they cannot use", async (_, user) => {
      mockUser = user;
      show();
      ask(kind, id);
      const alert = await screen.findByTestId("assist-emergency-needed");
      expect(alert).toHaveTextContent(`Not opened: ${label} · ${id}. ${NEEDS_GRANT}`);
      expect(screen.getByTestId("assist-emergency-others")).toHaveTextContent(NOT_YOURS);
      expect(screen.queryByTestId("assist-emergency-yours")).toBeNull();
      expect(screen.queryByTestId("assist-emergency-link")).toBeNull();
      expect(alert).not.toHaveTextContent(/open a grant|close the one you have|one grant open/i);
      expect(toast.error).not.toHaveBeenCalled();
    });
});

describe("which barn a grant is opened for", () => {
  test("a super admin refused a horse is told the grant is for its barn, and where that barn's id is listed", async () => {
    reads["horses/h-1"] = () => Promise.reject(needsGrant());
    show();
    ask("horses", "h-1");
    expect(await screen.findByTestId("assist-emergency-barn")).toHaveTextContent(HORSE_BARN);
    expect(screen.getByTestId("assist-emergency-needed")).toContainElement(screen.getByTestId("assist-emergency-barn"));
  });

  test("a refused facility gets no such line: the id that was asked for is the barn's", async () => {
    reads["facilities/barn-1"] = () => Promise.reject(needsGrant());
    show();
    ask("facilities", "barn-1");
    await screen.findByTestId("assist-emergency-needed");
    expect(screen.queryByTestId("assist-emergency-barn")).toBeNull();
  });

  test.each([["a platform admin", PLATFORM], ["a support admin", SUPPORT]])("%s, who cannot open a grant, is not told which barn", async (_, user) => {
    mockUser = user;
    reads["horses/h-1"] = () => Promise.reject(needsGrant());
    show();
    ask("horses", "h-1");
    await screen.findByTestId("assist-emergency-needed");
    expect(screen.queryByTestId("assist-emergency-barn")).toBeNull();
  });

  // Not new on this screen: the Horses section printed each horse's row before. The line above sends the reader to it,
  // so it is pinned here.
  test.each([["limited, with the switch on", () => limitedAccountView], ["whole, with it off", () => accountView]])(
    "the account lookup it points to shows each horse's barn id (%s)", async (_, view) => {
      reads["accounts/own-1"] = () => Promise.resolve({ data: view() });
      show();
      ask("accounts", "own-1");
      await screen.findByTestId("assist-account");
      expect(screen.getByTestId("assist-view")).toHaveTextContent('"id": "h-1", "name": "Juniper", "barn_id": "barn-1"');
    });
});

test("the link goes to the screen the admin menu calls Emergency access", async () => {
  reads["horses/h-1"] = () => Promise.reject(needsGrant());
  render(<MemoryRouter><AdminSidebar user={SUPER} /><AdminAssist /></MemoryRouter>);
  ask("horses", "h-1");
  const link = await screen.findByTestId("assist-emergency-link");
  const menu = screen.getByTestId("admin-nav-emergency_access");
  expect(link).toHaveAttribute("href", menu.getAttribute("href"));
  expect(menu).toHaveTextContent(link.textContent);
});

describe("after a refusal for want of a grant", () => {
  beforeEach(async () => {
    reads["horses/h-1"] = () => Promise.reject(needsGrant());
    show();
    ask("horses", "h-1");
    await screen.findByTestId("assist-emergency-needed");
  });

  test("what was typed stays, and the refusal goes on naming the record that was asked for", () => {
    expect(screen.getByTestId("assist-target-id")).toHaveValue("h-1");
    expect(screen.getByTestId("assist-reason")).toHaveValue("Owner asked for help");
    fireEvent.change(screen.getByTestId("assist-target-id"), { target: { value: "h-2" } });
    expect(screen.getByTestId("assist-emergency-needed")).toHaveTextContent("Not opened: Horse · h-1.");
  });

  test("the refusal goes as soon as the next Open starts, and a record that then opens shows none", async () => {
    let answer;
    reads["horses/h-1"] = () => new Promise((resolve) => { answer = resolve; });
    fireEvent.click(screen.getByTestId("assist-open-submit"));
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
    await act(async () => { answer({ data: horseView }); });
    expect(await screen.findByTestId("assist-horse")).toBeInTheDocument();
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
    expect(screen.getByTestId("admin-assist-page")).not.toHaveTextContent(/emergency/i);
  });

  test("a different failure next is a toast in the server's words, and the refusal is gone", async () => {
    reads["horses/h-9"] = () => Promise.reject(refused(404, "Horse not found."));
    ask("horses", "h-9");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Horse not found."));
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
  });

  test("a search leaves the refusal on the page: it is how the reader finds the account that lists the barn", async () => {
    reads.search = () => Promise.resolve({ data: { decision: "FD-2026-09-09-31", count: 1, limit: 25, items: [
      { id: "own-1", email: "owner@example.test", full_name: "Owner One", role: "horse_owner", role_status: "active", platform_role: null,
        barn_id: null, profile_type: null, enrollment_path: null, created_at: "2026-11-01T00:00:00+00:00" }] } });
    const before = screen.getByTestId("assist-emergency-needed").textContent;
    fireEvent.change(screen.getByTestId("assist-search-input"), { target: { value: "owner" } });
    fireEvent.click(screen.getByTestId("assist-search-submit"));
    expect(await screen.findByTestId("assist-pick-own-1")).toBeInTheDocument();
    expect(asked("search")).toHaveLength(1);
    expect(screen.getByTestId("assist-emergency-needed").textContent).toBe(before);
    expect(before).toContain("Not opened: Horse · h-1.");
  });

  test("it does not stay on the page for the next sign-in", async () => {
    mockUser = SUPPORT;
    fireEvent.change(screen.getByTestId("assist-search-input"), { target: { value: "x" } });   // any render reads the sign-in again
    await waitFor(() => expect(screen.queryByTestId("assist-emergency-needed")).toBeNull());
  });
});

test("a refusal that arrives after the sign-in changed says nothing", async () => {
  let refuse;
  reads["horses/h-1"] = () => new Promise((_, reject) => { refuse = reject; });
  show();
  ask("horses", "h-1");
  await waitFor(() => expect(asked("horses/h-1")).toHaveLength(1));
  mockUser = SUPPORT;
  fireEvent.change(screen.getByTestId("assist-search-input"), { target: { value: "x" } });
  await flush();
  await act(async () => { refuse(needsGrant()); });
  await flush();
  expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});

describe("a record on the page whose next read is refused for want of a grant", () => {
  // The reader opened it under a grant; the grant then expired or was closed, and they press Open again.
  test.each([
    ["horses", "h-1", horseView, "assist-horse", "Horse"],
    ["facilities", "barn-1", facilityView, "assist-facility", "Facility"],
  ])("%s: what the earlier read showed goes, and only the refusal names the record", async (kind, id, view, section, label) => {
    reads[`${kind}/${id}`] = () => Promise.resolve({ data: view });
    show();
    ask(kind, id);
    expect(await screen.findByTestId(section)).toBeInTheDocument();
    reads[`${kind}/${id}`] = () => Promise.reject(needsGrant());
    fireEvent.click(screen.getByTestId("assist-open-submit"));
    expect(await screen.findByTestId("assist-emergency-needed")).toHaveTextContent(`Not opened: ${label} · ${id}. ${NEEDS_GRANT}`);
    expect(screen.queryByTestId(section)).toBeNull();
    expect(screen.queryByTestId("assist-view")).toBeNull();
    expect(asked(`${kind}/${id}`)).toHaveLength(2);
  });

  test("another horse refused leaves the horse that did open on the page, under its own id", async () => {
    reads["horses/h-1"] = () => Promise.resolve({ data: horseView });
    reads["horses/h-2"] = () => Promise.reject(needsGrant());   // a horse in a barn the reader's grant is not for
    show();
    ask("horses", "h-1");
    expect(await screen.findByTestId("assist-horse")).toBeInTheDocument();
    ask("horses", "h-2");
    expect(await screen.findByTestId("assist-emergency-needed")).toHaveTextContent("Not opened: Horse · h-2.");
    expect(screen.getByTestId("assist-horse")).toBeInTheDocument();
    expect(screen.getByTestId("assist-view")).toHaveTextContent("Horse · h-1");
  });

  test("an account stays when its id is then asked for as a facility and refused: the view goes only for the same kind of record", async () => {
    // The facility read asks for a grant for whatever id it is given, before it looks the facility up (routes/admin_portal/assist.py).
    reads["accounts/own-1"] = () => Promise.resolve({ data: limitedAccountView });
    reads["facilities/own-1"] = () => Promise.reject(needsGrant());
    show();
    ask("accounts", "own-1");
    expect(await screen.findByTestId("assist-account")).toBeInTheDocument();
    ask("facilities", "own-1");
    expect(await screen.findByTestId("assist-emergency-needed")).toHaveTextContent("Not opened: Facility · own-1.");
    expect(screen.getByTestId("assist-account")).toBeInTheDocument();
    expect(screen.getByTestId("assist-view")).toHaveTextContent("Account · own-1");
  });

  test("a horse that opens again after its refusal is shown again, with no refusal", async () => {
    reads["horses/h-1"] = () => Promise.resolve({ data: horseView });
    show();
    ask("horses", "h-1");
    expect(await screen.findByTestId("assist-horse")).toBeInTheDocument();
    reads["horses/h-1"] = () => Promise.reject(needsGrant());
    fireEvent.click(screen.getByTestId("assist-open-submit"));
    await screen.findByTestId("assist-emergency-needed");
    reads["horses/h-1"] = () => Promise.resolve({ data: horseView });
    fireEvent.click(screen.getByTestId("assist-open-submit"));
    expect(await screen.findByTestId("assist-horse")).toBeInTheDocument();
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
  });
});

// The server sends a sentence with the code today (core/break_glass.require_grant). These three bodies are not sent by
// it: they pin only that the page puts nothing but text on the screen, and are no evidence of a state it can reach.
describe("a refusal with the emergency-access code and no sentence (not sent today)", () => {
  test.each([
    ["no message", { code: "break_glass_required" }],
    ["a message of spaces", { code: "break_glass_required", message: "   " }],
    ["a message that is not text", { code: "break_glass_required", message: { text: "Open a grant.", barn_id: "barn-1" } }],
  ])("%s: the page says in its own words that a grant is needed", async (_, detail) => {
    reads["horses/h-1"] = () => Promise.reject(refused(403, detail));
    show();
    ask("horses", "h-1");
    const alert = await screen.findByTestId("assist-emergency-needed");
    expect(alert).toHaveTextContent(`Not opened: Horse · h-1. ${NEEDS_GRANT_UNWORDED}`);
    expect(alert).not.toHaveTextContent("barn-1");
    expect(screen.getByTestId("assist-emergency-yours")).toHaveTextContent(YOURS);
    expect(toast.error).not.toHaveBeenCalled();
  });
});

// The line for a read the server refused because the record of the view could not be saved (lib/adminErrorText.js).
const READ_NOT_SHOWN = "Not shown. The record of this view could not be saved, so nothing was returned. Try again in a moment.";
const AUDIT_REFUSAL = { code: "audit_unavailable", action: "admin.assist.read.horse", action_id: null,
  message: "The audit store did not confirm this action's record, so it was not performed. Nothing was disclosed, charged or sent. Try again once audit is healthy." };

describe("a refusal that is not about emergency access stays a toast: the server's words, or the read's own line when the record of the view was not saved", () => {
  test.each([
    // core/permissions.require_platform_role sends this to anyone signed in without one of the three roles. A billing
    // admin is one the admin shell lets in (any platform role) and who can open this page by its address.
    ["a role refusal (sent to an admin whose platform role is not one of the three)", refused(403, "Platform role required: platform_admin, super_admin, support_admin"),
      "Platform role required: platform_admin, super_admin, support_admin", { id: "bill-1", platform_role: "billing_admin" }],
    ["a privileged session that sat idle (core/privileged_session.REFUSALS)",
      refused(403, "Privileged session expired (30 minutes idle): sign in again", { "x-privileged-session": "expired_idle" }),
      "Privileged session expired (30 minutes idle): sign in again"],
    // The server's sentence for this code was written for actions ("so it was not performed"); a read says what was not shown.
    ["an audit store that did not confirm the read", refused(503, AUDIT_REFUSAL), READ_NOT_SHOWN],
  ])("%s", async (_, failure, words, user = SUPER) => {
    mockUser = user;
    reads["horses/h-1"] = () => Promise.reject(failure);
    show();
    ask("horses", "h-1");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(words));
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
    expect(screen.getByTestId("admin-assist-page")).not.toHaveTextContent(/emergency/i);
  });
});

test("a search the audit store did not confirm is a toast with the read's own line, not the server's action sentence", async () => {
  reads.search = () => Promise.reject(refused(503, { ...AUDIT_REFUSAL, action: "admin.assist.read.search" }));
  show();
  fireEvent.change(screen.getByPlaceholderText("Email, name, or user id"), { target: { value: "juniper" } });
  fireEvent.submit(screen.getByTestId("assist-search").querySelector("form"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(READ_NOT_SHOWN));
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
});

test("an object with a message of its own is still shown in the server's words when a record is opened", async () => {
  // core/platform_assist.clean_case_ref: a reference that is too long or carries an unsafe character.
  const said = "A ticket or incident reference is optional; when given it must be one line of at most 120 characters.";
  reads["horses/h-1"] = () => Promise.reject(refused(422, { code: "assist_case_ref_invalid", message: said }));
  show();
  ask("horses", "h-1");
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(said));
  expect(toast.error).toHaveBeenCalledTimes(1);
});

describe("only text reaches a toast: the page's own line when the detail is not text, the server's words when it is (none of these is sent today)", () => {
  // sonner draws what it is given: a list or an object handed to toast.error would be drawn as a React child.
  const LIST = [{ loc: ["query", "q"], msg: "ensure this value has at least 2 characters", type: "value_error" }];
  test.each([
    ["a validation list", LIST],
    ["an object with no message", { code: "unexpected" }],
    ["an object whose message is not text", { code: "unexpected", message: { nested: true } }],
  ])("opening a record: %s", async (_, detail) => {
    reads["horses/h-1"] = () => Promise.reject(refused(422, detail));
    show();
    ask("horses", "h-1");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not open that record."));
    expect(toast.error.mock.calls.every(([said]) => typeof said === "string")).toBe(true);
  });

  test.each([
    ["a validation list", LIST, "Search failed."],
    ["an object with no message", { code: "unexpected" }, "Search failed."],
    ["an object whose message is not text", { code: "unexpected", message: { nested: true } }, "Search failed."],
    ["an object with a message", { code: "unexpected", message: "Search is closed." }, "Search is closed."],
    ["a string", "Platform role required", "Platform role required"],
  ])("searching: %s", async (_, detail, words) => {
    reads.search = () => Promise.reject(refused(422, detail));
    show();
    fireEvent.change(screen.getByPlaceholderText("Email, name, or user id"), { target: { value: "juniper" } });
    fireEvent.submit(screen.getByTestId("assist-search").querySelector("form"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(words));
    expect(toast.error.mock.calls.every(([said]) => typeof said === "string")).toBe(true);
  });
});

describe("an account view the server marks as limited", () => {
  beforeEach(() => { reads["accounts/own-1"] = () => Promise.resolve({ data: limitedAccountView }); });

  test("a super admin is told the horses and invoices are in brief, what a grant covers, and where to open one", async () => {
    show();
    ask("accounts", "own-1");
    const line = await screen.findByTestId("assist-account-limited");
    expect(line).toHaveTextContent(
      `Emergency access is switched on, so this lookup lists the account's horses and invoices in brief, without their records. ${YOURS}`);
    expect(screen.getByTestId("assist-emergency-link")).toHaveAttribute("href", "/admin/portal/emergency-access");
    expect(screen.getByTestId("assist-account")).toBeInTheDocument();
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
  });

  test.each([["a platform admin", PLATFORM], ["a support admin", SUPPORT]])("%s is told that only a super admin can open them", async (_, user) => {
    mockUser = user;
    show();
    ask("accounts", "own-1");
    const line = await screen.findByTestId("assist-account-limited");
    expect(line).toHaveTextContent(
      `Emergency access is switched on, so this lookup lists the account's horses and invoices in brief, without their records. ${NOT_YOURS}`);
    expect(screen.queryByTestId("assist-emergency-link")).toBeNull();
  });

  test("the line goes when another record is opened in its place", async () => {
    reads["horses/h-1"] = () => Promise.resolve({ data: horseView });
    show();
    ask("accounts", "own-1");
    await screen.findByTestId("assist-account-limited");
    ask("horses", "h-1");
    expect(await screen.findByTestId("assist-horse")).toBeInTheDocument();
    expect(screen.queryByTestId("assist-account-limited")).toBeNull();
  });
});

describe("a refusal while a limited account view is on the page", () => {
  const BRIEF = "Emergency access is switched on, so this lookup lists the account's horses and invoices in brief, without their records.";
  const both = async () => {
    reads["accounts/own-1"] = () => Promise.resolve({ data: limitedAccountView });
    reads["horses/h-1"] = () => Promise.reject(needsGrant());
    show();
    ask("accounts", "own-1");
    await screen.findByTestId("assist-account-limited");
    ask("horses", "h-1");
    return screen.findByTestId("assist-emergency-needed");
  };

  test("a super admin is told what a grant covers once, in the refusal, with one link; the account stays for its barn ids", async () => {
    const alert = await both();
    expect(screen.getAllByTestId("assist-emergency-yours")).toHaveLength(1);
    expect(screen.getAllByTestId("assist-emergency-link")).toHaveLength(1);
    expect(alert).toContainElement(screen.getByTestId("assist-emergency-link"));
    expect(screen.getByTestId("assist-account-limited").textContent.trim()).toBe(BRIEF);
    expect(screen.getByTestId("assist-view")).toHaveTextContent('"barn_id": "barn-1"');
  });

  test("once the next Open clears the refusal, the account's line says who can open a grant again, once", async () => {
    await both();
    ask("accounts", "own-1");
    await waitFor(() => expect(asked("accounts/own-1")).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId("assist-emergency-needed")).toBeNull());
    await waitFor(() => expect(screen.getByTestId("assist-account-limited")).toContainElement(screen.getByTestId("assist-emergency-yours")));
    expect(screen.getAllByTestId("assist-emergency-yours")).toHaveLength(1);
    expect(screen.getAllByTestId("assist-emergency-link")).toHaveLength(1);
    expect(screen.getByTestId("assist-account-limited")).toHaveTextContent(`${BRIEF} ${YOURS}`);
  });

  // The next Open here answers "not found", so no new account view lands: the line says it again because the refusal
  // went when that Open started, not because a fresh view arrived.
  test("the account's line says it again when the next Open fails another way, with the same account still on the page", async () => {
    await both();
    reads["horses/h-9"] = () => Promise.reject(refused(404, "Horse not found."));
    ask("horses", "h-9");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Horse not found."));
    expect(asked("accounts/own-1")).toHaveLength(1);
    expect(screen.queryByTestId("assist-emergency-needed")).toBeNull();
    expect(screen.getByTestId("assist-account-limited")).toContainElement(screen.getByTestId("assist-emergency-yours"));
    expect(screen.getAllByTestId("assist-emergency-yours")).toHaveLength(1);
    expect(screen.getAllByTestId("assist-emergency-link")).toHaveLength(1);
  });

  test.each([["a platform admin", PLATFORM], ["a support admin", SUPPORT]])("%s is told once that only a super admin can", async (_, user) => {
    mockUser = user;
    const alert = await both();
    expect(screen.getAllByTestId("assist-emergency-others")).toHaveLength(1);
    expect(alert).toContainElement(screen.getByTestId("assist-emergency-others"));
    expect(screen.getByTestId("assist-account-limited").textContent.trim()).toBe(BRIEF);
  });
});
