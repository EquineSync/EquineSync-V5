// FD-2026-10-05-48: add people at any time, by management or a trainer.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({__esModule:true,default:()=>({status:"account",ready:true,preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)})}));
let mockUser = { id: "t1", role: "trainer", barn_id:"barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../lib/api";
import { toast } from "sonner";
import AddPeople, { rolesFor } from "./AddPeople";

beforeEach(() => {
  api.post.mockReset(); api.post.mockImplementation(async(url,b)=>({data:{state:"completed",request_id:b.request_id,adapter:url.split("/")[2],action:url.split("/")[3],result:{id:"i1",mail_status:"queued"}}}));
  api.get.mockReset(); api.get.mockImplementation(async url=>({data:url.startsWith("/editor-sources/")?{source_version:"v1"}:[]}));
});

test("a trainer is offered client roles only; management is offered staff too", () => {
  expect(rolesFor("trainer").map((r) => r.v)).toEqual(["horse_owner", "parent", "rider"]);
  expect(rolesFor("barn_manager").map((r) => r.v)).toEqual(expect.arrayContaining(["horse_owner", "rider", "groom", "trainer"]));
  // The facility owner is management (10 Oct 2026): the same list as a manager.
  expect(rolesFor("barn_owner").map((r) => r.v)).toEqual(rolesFor("barn_manager").map((r) => r.v));
});

test("a trainer sends an invitation for a rider", async () => {
  mockUser = { id: "t1", role: "trainer", barn_id:"barn" };
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(()=>expect(screen.getByTestId("add-people-name")).toBeEnabled());
  await userEvent.type(screen.getByTestId("add-people-name"), "Riley Rider");
  await userEvent.type(screen.getByTestId("add-people-email"), "riley@example.com");
  await userEvent.selectOptions(screen.getByTestId("add-people-role"), "rider");
  expect(screen.queryByRole("option", { name: "Groom" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("add-people-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/workspace_invite/create", expect.objectContaining({data:{full_name: "Riley Rider", email: "riley@example.com", role: "rider", message: null},base_version:"v1"}),expect.objectContaining({_expectedUser:"t1",_expectedBarn:"barn"})));
});

test("a pending invitation can be sent again or withdrawn; an accepted one cannot", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id:"barn" };
  api.get.mockImplementation(async url => ({ data: url.startsWith("/editor-sources/") ? {source_version:"v1"} : [
    { id: "i1", email: "a@example.com", role: "horse_owner", status: "pending", created_at: "2026-10-05T10:00:00Z" },
    { id: "i2", email: "b@example.com", role: "groom", status: "accepted", created_at: "2026-10-04T10:00:00Z" },
  ] }));
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(()=>expect(screen.getByTestId("add-people-resend-i1")).toBeEnabled());
  await userEvent.click(screen.getByTestId("add-people-resend-i1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/workspace_invite_action/resend",expect.objectContaining({data:{target_id:"i1"}}),expect.any(Object)));
  await waitFor(()=>expect(screen.getByTestId("add-people-revoke-i1")).toBeEnabled());
  await userEvent.click(screen.getByTestId("add-people-revoke-i1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/workspace_invite_action/revoke",expect.objectContaining({data:{target_id:"i1"}}),expect.any(Object)));
  expect(screen.queryByTestId("add-people-resend-i2")).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Groom" })).toBeInTheDocument();
});

// Reliability R1 (13 Nov 2026): an address that has had its invitation mail for today says when it can be sent again
// (the server's instant, shown in the person's own zone) and holds Send Again until then; one whose time has passed doesn't.
test("a pending invitation at its daily mail limit says when it can be sent again", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id:"barn" };
  const later = new Date(Date.now() + 2 * 3600 * 1000).toISOString(), earlier = new Date(Date.now() - 60 * 1000).toISOString();
  api.get.mockImplementation(async url => ({ data: url.startsWith("/editor-sources/") ? {source_version:"v1"} : [
    { id: "i1", email: "a@example.com", role: "horse_owner", status: "pending", created_at: "2026-10-05T10:00:00Z", mail_available_at: later },
    { id: "i3", email: "c@example.com", role: "horse_owner", status: "pending", created_at: "2026-10-05T10:00:00Z", mail_available_at: earlier },
  ] }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  expect(await screen.findByTestId("add-people-send-again-after-i1")).toHaveTextContent(/^You can send again after .+\.$/);
  await waitFor(() => expect(screen.getByTestId("add-people-revoke-i1")).toBeEnabled());
  expect(screen.getByTestId("add-people-resend-i1")).toBeDisabled();
  expect(screen.getByTestId("add-people-resend-i3")).toBeEnabled();
  expect(screen.queryByTestId("add-people-send-again-after-i3")).not.toBeInTheDocument();
});

// Reliability R1 (13 Nov 2026): a create the server refused before writing anything (another send took the last of the
// day's invitation mail) is released on the screen with the limit's words, not left "awaiting a verified receipt".
test("a create refused by the invitation mail limit is released with the limit's words", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id:"barn" };
  const words = "You've sent 50 invitation emails in the last 24 hours. You can send more later.";
  api.post.mockImplementation(async (url, b) => ({ data: url.endsWith("/workspace_invite/create")
    ? { state: "rejected", request_id: b.request_id, adapter: "workspace_invite", action: "create",
        rejection_code: "module_action_not_applied", requires_source_review: true, message: words }
    : { state: "completed", request_id: b.request_id, result: { id: "x" } } }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("add-people-name")).toBeEnabled());
  const listReads = () => api.get.mock.calls.filter(([url]) => url === "/invites").length;
  const before = listReads();
  await userEvent.type(screen.getByTestId("add-people-email"), "late@example.com");
  await userEvent.click(screen.getByTestId("add-people-send"));
  expect(await screen.findByText(words)).toBeInTheDocument();
  expect(screen.queryByText(/awaiting a verified receipt/)).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("add-people-send")).toBeEnabled());
  expect(screen.getByTestId("add-people-email")).toHaveValue("late@example.com");   // kept, to send later
  await waitFor(() => expect(listReads()).toBeGreaterThan(before));
});

// Barn owners have no Staff menu entry (their menu and home are pinned), so this is their way to /staff.
test.each(["admin", "barn_owner", "barn_manager"])("%s gets a link to Staff", async (role) => {
  mockUser = { id: "m1", role, barn_id:"barn" };
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(()=>expect(screen.getByTestId("add-people-name")).toBeEnabled());
  expect(screen.getByRole("link", { name: "Staff" })).toHaveAttribute("href", "/staff");
});

test("a trainer, who can open this page, gets no link to Staff", async () => {
  mockUser = { id: "t1", role: "trainer", barn_id:"barn" };
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(()=>expect(screen.getByTestId("add-people-name")).toBeEnabled());
  expect(screen.queryByTestId("add-people-staff-link")).not.toBeInTheDocument();
});

test("a resend the server proves saved nothing frees the page, says why, and reads the version before the list", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id: "barn" };
  const pending = { id: "inv1", email: "owner@example.com", full_name: "Owner", role: "horse_owner", status: "pending" };
  const reads = [];
  api.get.mockImplementation(async (url) => {
    reads.push(url);
    return { data: url.startsWith("/editor-sources/") ? { source_version: "v1" } : [pending] };
  });
  api.post.mockImplementation(async (url, b) => ({ data: { state: "rejected", request_id: b.request_id, adapter: "workspace_invite_action",
    action: "resend", rejection_code: "module_action_not_applied", requires_source_review: true,
    message: "Invitations changed. Review the current list before acting." } }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  const again = await screen.findByTestId("add-people-resend-inv1");
  await waitFor(() => expect(again).toBeEnabled());
  reads.length = 0;
  await userEvent.click(again);
  expect(await screen.findByText("Invitations changed. Review the current list before acting.")).toBeInTheDocument();
  await waitFor(() => expect(reads).toEqual(expect.arrayContaining(["/invites"])));
  expect(reads.filter((u) => u === "/invites" || u.startsWith("/editor-sources/")))
    .toEqual(["/editor-sources/workspace_invite_action", "/editor-sources/workspace_invite", "/invites"]);
  await waitFor(() => expect(screen.getByTestId("add-people-resend-inv1")).toBeEnabled());  // not held
});

// A completed action reads both editors' versions, then the list, and nothing after it, so the next action of either
// kind is checked against the invitations shown. Each version read returns a new value, so a read after the list
// would leave a base newer than the rows.
const versionsThenList = (pending) => {
  let n = 0; const reads = [];
  api.get.mockImplementation(async (url) => {
    if (url.startsWith("/editor-sources/")) { const v = `v${++n}`; reads.push([url, v]); return { data: { source_version: v } }; }
    reads.push([url]); return { data: url === "/invites" ? pending : [] };
  });
  return reads;
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test("a completed resend reads both versions before the list, and the next action is checked against them", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id: "barn" };
  const reads = versionsThenList([{ id: "inv1", email: "owner@example.com", role: "horse_owner", status: "pending" }]);
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("add-people-resend-inv1")).toBeEnabled());
  await waitFor(() => expect(screen.getByTestId("add-people-name")).toBeEnabled());
  reads.length = 0;
  await userEvent.click(screen.getByTestId("add-people-resend-inv1"));
  await waitFor(() => expect(reads.map(([u]) => u)).toContain("/invites"));
  await settle();
  expect(reads.map(([u]) => u)).toEqual(["/editor-sources/workspace_invite_action", "/editor-sources/workspace_invite", "/invites"]);
  const [[, action]] = reads;
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  await waitFor(() => expect(screen.getByTestId("add-people-revoke-inv1")).toBeEnabled());
  reads.length = 0;
  await userEvent.click(screen.getByTestId("add-people-revoke-inv1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].base_version).toBe(action);  // the action version read before the list
  await waitFor(() => expect(reads.map(([u]) => u)).toContain("/invites"));
  await settle();
  const [, [, create]] = reads;  // the revoke's own success: action version, create version, list
  await userEvent.type(screen.getByTestId("add-people-email"), "new@example.com");
  await waitFor(() => expect(screen.getByTestId("add-people-send")).toBeEnabled());
  await userEvent.click(screen.getByTestId("add-people-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][0]).toBe("/editor-commands/workspace_invite/create");
  expect(api.post.mock.calls[2][1].base_version).toBe(create);  // the create version read before the list

  confirm.mockRestore();
});

test("a completed invitation reads both versions before the list, and nothing after it", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id: "barn" };
  const reads = versionsThenList([]);
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("add-people-name")).toBeEnabled());
  await userEvent.type(screen.getByTestId("add-people-email"), "new@example.com");
  reads.length = 0;
  await userEvent.click(screen.getByTestId("add-people-send"));
  await waitFor(() => expect(reads.map(([u]) => u)).toContain("/invites"));
  await settle();
  expect(reads.map(([u]) => u)).toEqual(["/editor-sources/workspace_invite", "/editor-sources/workspace_invite_action", "/invites"]);
});

// C47 silent hold (core/invite_holds): with the minor sender policy on, every invitation that did not fail reads
// "saved", whatever its address, so the screen says only that.
test("an invitation the server reads as saved says Invitation saved, nothing about the email", async () => {
  mockUser = { id: "t1", role: "trainer", barn_id:"barn" };
  api.post.mockImplementation(async(url,b)=>({data:{state:"completed",request_id:b.request_id,adapter:url.split("/")[2],action:url.split("/")[3],result:{id:"i1",mail_status:"saved"}}}));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(()=>expect(screen.getByTestId("add-people-name")).toBeEnabled());
  await userEvent.type(screen.getByTestId("add-people-name"), "Riley Rider");
  await userEvent.type(screen.getByTestId("add-people-email"), "riley@example.com");
  await userEvent.selectOptions(screen.getByTestId("add-people-role"), "rider");
  await userEvent.click(screen.getByTestId("add-people-send"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Invitation saved"));
  expect(toast.success.mock.calls.flat().join(" ")).not.toMatch(/email/);
});

// CodeRabbit on #1516: with C47 on, a send runs after the answer, so a real failure only shows once it settles. The
// list says so in words, and the page reads the list again shortly after each send.
test("a pending invitation whose send really failed says Not delivered; a saved one says nothing", async () => {
  mockUser = { id: "m1", role: "barn_manager", barn_id: "barn" };
  api.get.mockImplementation(async url => ({ data: url.startsWith("/editor-sources/") ? {source_version:"v1"} : [
    { id: "f1", email: "a@example.com", role: "horse_owner", status: "pending", created_at: "2026-11-15T10:00:00Z", sends: [{ status: "error" }] },
    { id: "s1", email: "b@example.com", role: "horse_owner", status: "pending", created_at: "2026-11-15T10:00:00Z", sends: [{ status: "saved" }] },
    { id: "a1", email: "c@example.com", role: "horse_owner", status: "accepted", created_at: "2026-11-15T10:00:00Z", sends: [{ status: "error" }] },
  ] }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  expect(await screen.findByTestId("add-people-not-delivered-f1")).toHaveTextContent("Not delivered. Check the email address, then use Send Again.");
  expect(screen.queryByTestId("add-people-not-delivered-s1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("add-people-not-delivered-a1")).not.toBeInTheDocument();
});

test("an older read of the list that answers last never brings back a row a newer read removed", async () => {
  // The read a few seconds after Send Again (lib/inviteSends) is not awaited, so a withdrawal can come while it is out.
  mockUser = { id: "m1", role: "barn_manager", barn_id: "barn" };
  const pending = { id: "w1", email: "a@example.com", role: "horse_owner", status: "pending", created_at: "2026-11-15T10:00:00Z" };
  let releaseLate;
  let reads = 0;
  api.get.mockImplementation(async url => {
    if (url.startsWith("/editor-sources/")) return { data: { source_version: "v1" } };
    reads += 1;
    if (reads === 3) return new Promise(resolve => { releaseLate = () => resolve({ data: [pending] }); });  // the late read
    return { data: [reads >= 4 ? { ...pending, status: "revoked" } : pending] };
  });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("add-people-resend-w1")).toBeEnabled());
  await userEvent.click(screen.getByTestId("add-people-resend-w1"));          // read 2, awaited by the action
  await waitFor(() => expect(releaseLate).toBeDefined(), { timeout: 7000 });   // read 3, SETTLE_MS later
  await waitFor(() => expect(screen.getByTestId("add-people-revoke-w1")).toBeEnabled());
  await userEvent.click(screen.getByTestId("add-people-revoke-w1"));          // read 4: withdrawn
  await waitFor(() => expect(screen.getByTestId("add-people-invite-w1")).toHaveTextContent("withdrawn"));
  releaseLate();
  await new Promise(r => setTimeout(r, 20));
  expect(screen.getByTestId("add-people-invite-w1")).toHaveTextContent("withdrawn");
  expect(screen.queryByTestId("add-people-revoke-w1")).not.toBeInTheDocument();
  window.confirm.mockRestore();
}, 15000);
