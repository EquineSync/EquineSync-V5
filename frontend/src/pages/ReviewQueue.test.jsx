// B12 review G: a Barn Owner counts as barn management within the active barn for ordinary owner updates (create,
// review, publish and archive). The review queue, its route, its menu entry and the menu's waiting badge admit them;
// roles other than admin, barn owner, barn manager and trainer stay out of the page, as before.
import React from "react";
import fs from "fs";
import path from "path";
import { parse } from "@babel/parser";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, activeBarn: { get: () => "barn" } }));
jest.mock("../hooks/useOwnerUpdateRecoveryContexts", () => () => ({ items: [] }));
// A stand-in with the real control's test id: the queue lists a row with its Request changes (finding 6).
jest.mock("../components/OwnerUpdateEditors", () => ({ OwnerUpdateEditor: () => null,
  ReviewNoteEditor: ({ update }) => <button data-testid={`review-request-changes-${update.id}`}>Request changes</button> }));
jest.mock("../lib/recoveryLifecycle", () => ({ ...jest.requireActual("../lib/recoveryLifecycle"), registerRecoveryLifecycle: () => () => {} }));
jest.mock("../lib/ownerNeeded", () => ({ ...jest.requireActual("../lib/ownerNeeded"), withMergedHorses: (config) => config }));
jest.mock("../components/ProfileMenu", () => () => <button>Profile</button>);
jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

import { api } from "../lib/api";
import { ROLE_GROUPS } from "../lib/permissions";
import { getRoleNavigation } from "../lib/roleNavigation";
import Sidebar from "../components/Sidebar";
import ReviewQueue from "./ReviewQueue";

const SHOWN = { update_id: "u1", horse_id: "h1", body: "Mercury finished the evening hand-walk.", reviewed_version: "v3",
  visibility: "owner_facing", audience_user_ids: ["own"], audience: [{ id: "own", name: "Olive Owner" }] };
const WAITING = { id: "u1", horse_id: "h1", body: SHOWN.body, kind: "routine", visibility: "owner_facing", status: "pending_review",
  sensitive: false, author_user_id: "tr", created_at: "2026-12-05", updated_at: "v3", may_publish: true };
const REVIEWERS = ["admin", "barn_owner", "barn_manager", "trainer"];
const OTHERS = ["groom", "working_student", "horse_owner", "parent", "rider"];

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: SHOWN });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [WAITING] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
});
const as = (role) => { mockUser = { id: `synthetic-${role}`, role, barn_id: "barn" }; };
const queue = () => render(<MemoryRouter initialEntries={["/review-queue"]}><Routes>
  <Route path="/review-queue" element={<ReviewQueue />} /><Route path="/" element={<div data-testid="sent-home" />} />
</Routes></MemoryRouter>);

// The admin, barn manager and trainer rows passed before the change (controls).
test.each(REVIEWERS)("B12 G: the review queue opens for %s, who can approve from it", async (role) => {
  as(role);
  queue();
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  expect(await screen.findByTestId("review-approve-confirm-u1-copy")).toHaveTextContent(SHOWN.body);
  expect(screen.queryByTestId("sent-home")).not.toBeInTheDocument();
});

// Controls: these roles were already sent away.
test.each(OTHERS)("B12 G: the review queue sends %s away and reads nothing for them", async (role) => {
  as(role);
  queue();
  expect(await screen.findByTestId("sent-home")).toBeInTheDocument();
  expect(screen.queryByTestId("review-queue")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/owner-updates?status=pending_review");
});

// The route keeps every role it admitted and adds the barn owner; the page itself sends the roles that are not reviewers
// home (above), as before. The packet confines the barn owner's screen change to the owner-update surfaces.
test("B12 G: the /review-queue route adds the barn owner to the roles it admitted", () => {
  const found = [];
  (function visit(node) {
    if (!node || typeof node !== "object") return;
    found.push(node);
    Object.values(node).forEach((value) => (Array.isArray(value) ? value.forEach(visit) : visit(value)));
  })(parse(fs.readFileSync(path.join(__dirname, "../App.js"), "utf8"), { sourceType: "module", plugins: ["jsx"] }));
  const routes = found.filter((n) => n.type === "JSXElement" && n.openingElement.name.name === "Route"
    && n.openingElement.attributes.find((a) => a.name?.name === "path")?.value?.value === "/review-queue");
  expect(routes).toHaveLength(1);
  const element = routes[0].openingElement.attributes.find((a) => a.name?.name === "element").value.expression;
  expect(element.callee.name).toBe("permit");
  expect(element.arguments[0].openingElement.name.name).toBe("ReviewQueue");
  const roles = element.arguments[1];
  expect(roles.type).toBe("ArrayExpression");
  const admitted = roles.elements.flatMap((e) => (e.type === "SpreadElement"
    ? ROLE_GROUPS[e.argument.property.name] : [e.value]));
  expect([...new Set(admitted)].sort()).toEqual([...new Set([...ROLE_GROUPS.communication, "barn_owner"])].sort());
  expect(admitted).toEqual(expect.arrayContaining(REVIEWERS));
});

test("B12 G: a barn owner's menu reaches the review queue once, and no other role gains it", () => {
  const paths = (role) => getRoleNavigation({ id: "actor", barn_id: "barn-a", role }).flatMap((section) => section.items).map((entry) => entry.to);
  expect(paths("barn_owner").filter((to) => to === "/review-queue")).toHaveLength(1);
  for (const role of OTHERS) expect(paths(role)).not.toContain("/review-queue");
});

test("B12 G: a barn owner's menu shows how many updates are waiting for review", async () => {
  as("barn_owner");
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/owner-updates?status=pending_review" ? [WAITING, { ...WAITING, id: "u2" }] : [] }));
  render(<MemoryRouter initialEntries={["/review-queue"]}><Sidebar /></MemoryRouter>);
  expect(await screen.findByTestId("review-queue-badge")).toHaveTextContent("2");
});

// Controls: these menus never asked.
test.each(["groom", "horse_owner"])("B12 G: the menu asks no review count for %s", async (role) => {
  as(role);
  render(<MemoryRouter initialEntries={["/"]}><Sidebar /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("sidebar")).toBeInTheDocument());
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/owner-updates?status=pending_review");
  expect(screen.queryByTestId("review-queue-badge")).not.toBeInTheDocument();
});

// #1888, the lead's review of 93696836 (item 4): a trainer who is not this horse's trainer is refused its preview and its
// approval by the server. The rows the server lists for them say they may not approve them, so the queue offers them
// no Approve and the menu's badge counts nothing for them; it counts only the rows this person may approve. They may
// still send the update back (the review capability alone), so the rows stay listed (the review of this successor,
// finding 6).
test("item 4: a trainer the server refuses sees no row to approve and no badge, and their preview is never asked", async () => {
  as("trainer");
  api.get.mockImplementation((url) => {
    if (url.includes("/publication-preview")) return Promise.reject({ response: { status: 403, data: { detail: "Not this horse's trainer" } } });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [{ ...WAITING, may_publish: false }, { ...WAITING, id: "u2", may_publish: false }] });
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter initialEntries={["/review-queue"]}><Sidebar /><Routes><Route path="/review-queue" element={<ReviewQueue />} /></Routes></MemoryRouter>);
  expect(await screen.findByTestId("review-row-u1")).toBeInTheDocument();
  expect(screen.queryByTestId("review-empty")).not.toBeInTheDocument();
  expect(screen.queryByTestId("review-approve-u1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("review-approve-u2")).not.toBeInTheDocument();
  expect(screen.getByTestId("review-request-changes-u1")).toBeInTheDocument();
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/owner-updates?status=pending_review").length).toBeGreaterThanOrEqual(2));
  expect(screen.queryByTestId("review-queue-badge")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url).filter((url) => url.includes("/publication-preview"))).toEqual([]);
});

test("item 4: the menu's badge counts only the waiting updates this person may approve", async () => {
  as("barn_owner");
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/owner-updates?status=pending_review"
    ? [WAITING, { ...WAITING, id: "u2", may_publish: false }, { ...WAITING, id: "u3" }] : [] }));
  render(<MemoryRouter initialEntries={["/review-queue"]}><Sidebar /></MemoryRouter>);
  expect(await screen.findByTestId("review-queue-badge")).toHaveTextContent("2");
});
