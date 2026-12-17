// FD-2026-10-02-44: a public signup creates its own barn or asks to join one.

const mockTransitionExecute=jest.fn();
// The options each editor was last given, by name, so a test can read whether the screen enabled it.
const mockEditorOptions={};
// Like the real hook (hooks/useOperationalRecovery.js useOperationalContext), the mock locks for good when the
// signed-in account's identity changes under the page: onLock runs and every later read is refused.
jest.mock("../hooks/useCareEditor",()=>({__esModule:true,default:options=>{mockEditorOptions[options.name]=options;const React=require("react");const [busy,setBusy]=React.useState(false);const account=require("../context/AuthContext").useAuth().user;const identity=JSON.stringify([account?.id,account?.barn_id||null,account?.role,account?.platform_role]);const first=React.useRef(identity);const locked=first.current!==identity;const onLock=React.useRef(options.onLock);onLock.current=options.onLock;React.useEffect(()=>{if(locked)onLock.current?.();},[locked]);const isLocked=React.useRef(locked);isLocked.current=locked;const read=React.useCallback((...args)=>isLocked.current?Promise.reject(new Error("This editor's context changed.")):require("../lib/api").api.get(...args),[]);return {busy,read,disabled:false,locked,pending:false,recovery:{status:"inactive"},guardLeave:fn=>fn(),execute:async(action,data)=>{setBusy(true);try{const result=await mockTransitionExecute(action,data);if(result)await options.onSuccess?.(result.data,action);return result;}finally{setBusy(false);}}};}}));
jest.mock("../hooks/useCareRead",()=>({__esModule:true,default:()=>require("../lib/api").api.get}));
beforeEach(()=>{mockTransitionExecute.mockReset();mockTransitionExecute.mockResolvedValue({data:{ok:true}});});
import React from "react";
const mockCreate=jest.fn();
jest.mock("../hooks/useBarnCreation",()=>({__esModule:true,default:options=>({disabled:false,recovery:{status:"inactive"},execute:async()=>{const out=await mockCreate(options.form);if(out==="refused"){await options.onRefused?.();return false;}await options.onAccepted?.({id:"created"});return true;}})}));
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockRefresh = jest.fn();
let mockUser = { id: "u1", role: "horse_owner", workspace: "private" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefresh }) }));
import { api } from "../lib/api";
import BarnAccess from "./BarnAccess";
import BarnJoinRequestsCard from "../components/BarnJoinRequestsCard";
import { resolvePostLoginPath, SETUP_ROUTE } from "../lib/roleLanding";

const access = (over = {}) => ({ workspace: "private", barn: null, can_create_barn: true, can_request_to_join: true,
  facility_types: ["boarding", "training"], requests: [], ...over });

beforeEach(() => { api.post.mockReset(); api.post.mockResolvedValue({ data: {} }); api.get.mockReset(); mockRefresh.mockReset(); mockUser = { id: "u1", role: "horse_owner", workspace: "private" }; });

test("searching shows barn names and asking sends a request", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access() : [{ id: "b1", name: "Willow Creek", facility_type: "boarding" }] }));
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  await userEvent.type(await screen.findByTestId("barn-access-query"), "willow");
  await userEvent.click(screen.getByTestId("barn-access-search"));
  await userEvent.click(await screen.findByTestId("barn-access-ask-b1"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("request", { barn_id: "b1", message: null }));
});

test("creating a barn posts the name and refreshes the session", async () => {
  api.get.mockResolvedValue({ data: access({ can_request_to_join: false }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(screen.queryByTestId("barn-access-join")).not.toBeInTheDocument();
  await userEvent.type(await screen.findByTestId("barn-access-name"), "Hollow Oak");
  await userEvent.click(screen.getByTestId("barn-access-create-submit"));
  await waitFor(() => expect(mockCreate).toHaveBeenCalledWith({name:"Hollow Oak",kind:"boarding"}));
  await waitFor(() => expect(mockRefresh).toHaveBeenCalled());
});

test("a pending request can be withdrawn; an invite-only account is told so", async () => {
  api.get.mockResolvedValue({ data: access({ can_create_barn: false, can_request_to_join: false,
    requests: [{ id: "r1", barn_name: "Willow Creek", status: "pending", role: "rider" }] }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-invite-only")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("barn-access-withdraw-r1"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("withdraw", {request_id:"r1"}));
});

test("management approves a request after confirming", async () => {
  api.get.mockResolvedValue({ data: { pending: [{ id: "r1", requester_name: "Olive", requester_email: "o@x.test", role: "horse_owner", created_at: "2026-10-02T10:00:00Z" }], answered: [] } });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<BarnJoinRequestsCard />);
  await userEvent.click(await screen.findByTestId("barn-join-approve-r1"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("approve", {confirmed:true}));
});

test("a request from someone whose account was deleted is listed as withdrawn, with nothing left to answer", async () => {
  // What core.barn_joining.forget_person leaves of a request that was waiting.
  api.get.mockResolvedValue({ data: { pending: [], answered: [{ id: "r9", requester_name: "Deleted User", requester_email: null, message: null, role: "rider", status: "withdrawn", created_at: "2026-10-02T10:00:00Z", decided_at: "2026-12-15T10:00:00Z" }] } });
  const { container } = render(<BarnJoinRequestsCard />);
  expect(await screen.findByText(/^Deleted User · /)).toBeInTheDocument();
  expect(container).toHaveTextContent(/withdrawn/i);
  expect(container).not.toHaveTextContent(/undefined|null/);
  expect(screen.queryByTestId("barn-join-approve-r9")).toBeNull();
});

test("a barn owner with no barn lands on the create-or-join page; an owner on their own does not", () => {
  expect(resolvePostLoginPath({ id: "u", role: "barn_owner", workspace: "private", email_verified: true })).toBe("/barn-access");
  expect(resolvePostLoginPath({ id: "u", role: "horse_owner", workspace: "private" })).not.toBe("/barn-access");
  expect(resolvePostLoginPath({ id: "u", role: "barn_manager", workspace: "barn" })).not.toBe("/barn-access");
});


test("join authoring is frozen until the submitted action is acknowledged", async()=>{
  let finish; mockTransitionExecute.mockImplementation(()=>new Promise(resolve=>{finish=resolve;}));
  api.get.mockImplementation(url=>Promise.resolve({data:url==="/barn-access"?access():[{id:"b1",name:"Willow"}]}));
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  await userEvent.type(await screen.findByTestId("barn-access-query"),"willow");
  await userEvent.click(screen.getByTestId("barn-access-search"));
  await userEvent.type(await screen.findByTestId("barn-access-message"),"Original note");
  await userEvent.click(screen.getByTestId("barn-access-ask-b1"));
  expect(screen.getByTestId("barn-access-message")).toBeDisabled();
  await userEvent.type(screen.getByTestId("barn-access-message")," new edit");
  expect(screen.getByTestId("barn-access-message")).toHaveValue("Original note");
  await act(async()=>finish({data:{id:"request"}}));
});

test("creation authoring is frozen until the submitted creation completes", async()=>{
 let finish;mockCreate.mockImplementation(()=>new Promise(resolve=>{finish=resolve;}));
 api.get.mockResolvedValue({data:access({can_request_to_join:false})});
 render(<MemoryRouter><BarnAccess /></MemoryRouter>);
 await userEvent.type(await screen.findByTestId("barn-access-name"),"Original Barn");
 await userEvent.click(screen.getByTestId("barn-access-create-submit"));
 expect(screen.getByTestId("barn-access-name")).toBeDisabled();
 await userEvent.type(screen.getByTestId("barn-access-name")," changed");
 expect(screen.getByTestId("barn-access-name")).toHaveValue("Original Barn");
 await act(async()=>finish(true));mockCreate.mockReset();
});

test("an old barn search cannot replace a newer query result",async()=>{
 const answers={};api.get.mockImplementation((url,config)=>url==="/barn-access"?Promise.resolve({data:access()}):url==="/barn-access/barns"?new Promise(resolve=>{answers[config.params.q]=resolve;}):Promise.resolve({data:{receipts:[]}}));
 render(<MemoryRouter><BarnAccess /></MemoryRouter>);
 const query=await screen.findByTestId("barn-access-query");await userEvent.type(query,"old");await userEvent.click(screen.getByTestId("barn-access-search"));
 await userEvent.clear(query);await userEvent.type(query,"new");await userEvent.click(screen.getByTestId("barn-access-search"));
 await act(async()=>answers.new({data:[{id:"new",name:"New result"}]}));
 await act(async()=>answers.old({data:[{id:"old",name:"Old result"}]}));
 expect(screen.getByTestId("barn-access-result-new")).toBeInTheDocument();expect(screen.queryByTestId("barn-access-result-old")).not.toBeInTheDocument();
});

test("21n: a trainer reads the invitation words, and an old request says why and can be withdrawn", async () => {
  api.get.mockResolvedValue({ data: access({ can_request_to_join: false, joins_by_invitation: true,
    join_by_invitation_note: "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email.",
    requests: [{ id: "r2", barn_name: "Willow Creek", status: "pending", role: "trainer", approvable: false,
                 not_approvable_note: "This barn can no longer approve a trainer's request. Ask them to invite you by email." }] }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-invite-only")).toHaveTextContent("This account joins a barn by the barn's own invitation. Ask the barn to invite you by email.");
  expect(screen.queryByTestId("barn-access-join")).not.toBeInTheDocument();
  expect(screen.getByTestId("barn-access-request-note-r2")).toHaveTextContent("This barn can no longer approve a trainer's request. Ask them to invite you by email.");
  // The withdraw goes through the barn_join editor, which the screen must enable for a pending request even though
  // a trainer can no longer ask (BarnAccess.jsx's enabled rule).
  expect(mockEditorOptions.barn_join.enabled).toBe(true);
  await userEvent.click(screen.getByTestId("barn-access-withdraw-r2"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("withdraw", {request_id:"r2"}));
});

test("21n: the barn sees no Approve on a trainer's old request, only why, and can still decline", async () => {
  api.get.mockResolvedValue({ data: { pending: [{ id: "r3", requester_name: "Tess", requester_email: "t@x.test", role: "trainer",
    created_at: "2026-11-10T10:00:00Z", approvable: false,
    not_approvable_note: "Barns add trainers by invitation. Invite this trainer by email instead." }], answered: [] } });
  render(<MemoryRouter><BarnJoinRequestsCard /></MemoryRouter>);
  expect(await screen.findByTestId("barn-join-not-approvable-r3")).toHaveTextContent("Barns add trainers by invitation. Invite this trainer by email instead.");
  expect(screen.queryByTestId("barn-join-approve-r3")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("barn-join-decline-r3"));
  await userEvent.click(screen.getByRole("button", { name: "Confirm decline" }));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("decline", { reason: null, confirmed: true }));
});

test("21n: every account on its own, a new barn owner too, reads the same invitation words and can still create", async () => {
  api.get.mockResolvedValue({ data: access({ can_request_to_join: false, joins_by_invitation: true,
    join_by_invitation_note: "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email." }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-name")).toBeInTheDocument();
  expect(screen.getByTestId("barn-access-invite-only")).toHaveTextContent("This account joins a barn by the barn's own invitation. Ask the barn to invite you by email.");
  expect(screen.queryByTestId("barn-access-join")).not.toBeInTheDocument();
});

// 21m (lead, 15 Nov 2026): while payment before access covers barn owners a horse owner cannot create a barn. The
// server says so (can_create_barn false, and why); the screen offers no create card and shows the server's words.
test("21m: a horse owner who cannot create a barn is offered no create card and is told why", async () => {
  const note = "A horse owner account can't create a barn. To run a barn too, contact support@equine-sync.com.";
  const invite = "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email.";
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access({ can_create_barn: false, cannot_create_barn_note: note,
    can_request_to_join: false, joins_by_invitation: true, join_by_invitation_note: invite }) : [] }));
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-cannot-create")).toHaveTextContent(note);
  expect(screen.queryByTestId("barn-access-create")).toBeNull();
  // Since 21n a barn's invitation is the only way in: the one invitation card follows the note, set apart from it.
  const card = screen.getByTestId("barn-access-invite-only");
  expect(card).toHaveTextContent(invite);
  expect(card.className).toContain("mt-6");
  expect(screen.queryByTestId("barn-access-join")).toBeNull();
});

test("21m: an account that may create a barn is shown the card and no such note", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access() : [] }));
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-create")).toBeInTheDocument();
  expect(screen.queryByTestId("barn-access-cannot-create")).toBeNull();
});

// The lead's reviewer on #1539 (after 78): the form was offered from an answer that is no longer true (the gate was
// switched on, or the account changed, since the page loaded). After the refusal the page reads again what the
// account may do, and the note takes the form's place.
test("an account refused as one that cannot create a barn is shown the note in place of the form", async () => {
  const note = "A horse owner account can't create a barn. To run a barn too, contact support@equine-sync.com.";
  let may = true;
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access"
    ? access(may ? {} : { can_create_barn: false, cannot_create_barn_note: note }) : [] }));
  mockCreate.mockImplementation(async () => { may = false; return "refused"; });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  await userEvent.type(await screen.findByTestId("barn-access-name"), "Oak Hill");
  await userEvent.click(screen.getByTestId("barn-access-create-submit"));
  expect(await screen.findByTestId("barn-access-cannot-create")).toHaveTextContent(note);
  expect(screen.queryByTestId("barn-access-create")).toBeNull();
  mockCreate.mockReset();
});

// Independent review of the after-78 items: the page listed EVERY receipt that is not completed as "awaiting
// confirmation; do not create another facility", a released one included (the server says nothing was made).
test("a creation the server released is not listed as awaiting confirmation; a pending one still is", async () => {
  const released = { request_id: "r-released", adapter: "care_editor_barn_create", action: "create", state: "rejected",
    rejection_code: "module_action_not_applied", requires_source_review: true, message: "Nothing was saved." };
  let receipts = [released];
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access() : { receipts } }));
  const first = render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-create")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/barn-access/creation-receipts"));
  expect(screen.queryByText(/awaiting confirmation/)).toBeNull();
  expect(screen.queryByText("Facility creation activity")).toBeNull();
  first.unmount();
  receipts = [released, { request_id: "r-pending", adapter: "care_editor_barn_create", action: "create", state: "pending" }];
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findAllByText("Creation outcome is awaiting confirmation; do not create another facility.")).toHaveLength(1);
});

// Independent review, second pass: the page is told of a release that says nothing about the account too (a creation
// that did not commit: "try again"). If the read that follows fails, the page must keep what it was showing; the
// page's ordinary load clears it, and an empty page would take the form and the notice with it.
test("a re-read that fails after a refusal leaves the page as it was", async () => {
  let fail = false;
  api.get.mockImplementation((url) => (url === "/barn-access" && fail
    ? Promise.reject({ response: { status: 503 } })
    : Promise.resolve({ data: url === "/barn-access" ? access() : [] })));
  mockCreate.mockImplementation(async () => { fail = true; return "refused"; });
  try {
    render(<MemoryRouter><BarnAccess /></MemoryRouter>);
    await userEvent.type(await screen.findByTestId("barn-access-name"), "Oak Hill");
    const reads = api.get.mock.calls.filter(([url]) => url === "/barn-access").length;
    await userEvent.click(screen.getByTestId("barn-access-create-submit"));
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/barn-access").length).toBe(reads + 1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve)); });     // the failed read has been handled
    expect(screen.getByTestId("barn-access-create")).toBeInTheDocument();
    expect(screen.getByTestId("barn-access-name")).toHaveValue("Oak Hill");
  } finally { mockCreate.mockReset(); }
});

// The lead's review of #1553. A create can be refused because the account's plan lapsed after the page loaded (the
// server's 402, before or after the editor's claim). The page showed the refusal's words and nothing else: no way to
// the Subscription page. After any refusal it reads the signed-in account again, as well as what the account may do;
// the app's payment gate then takes an account that must pay to its Subscription page.
test("after a refused creation the page reads the signed-in account again, even when that read fails", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access() : [] }));
  mockCreate.mockImplementation(async () => "refused");
  mockRefresh.mockRejectedValue(new Error("offline"));
  try {
    render(<MemoryRouter><BarnAccess /></MemoryRouter>);
    await userEvent.type(await screen.findByTestId("barn-access-name"), "Oak Hill");
    const reads = api.get.mock.calls.filter(([url]) => url === "/barn-access").length;
    await userEvent.click(screen.getByTestId("barn-access-create-submit"));
    await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
    // What the account may do is read again all the same, and the page stays.
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/barn-access").length).toBe(reads + 1));
    expect(screen.getByTestId("barn-access-create")).toBeInTheDocument();
  } finally { mockCreate.mockReset(); }
});

// CodeRabbit on #1568. The account read after a refusal can come back CHANGED (its role or barn moved since the
// page loaded: that is one reason a creation is refused). The page's editors lock for good when the identity under
// them changes, and clear what the page shows, so the page went blank until it was left and opened again. The page
// starts again for the account as it now is.
test("an account that comes back changed after a refusal is shown its own page, not a blank one", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access"
    ? (mockUser.role === "trainer" ? access({ can_create_barn: false }) : access())
    : [] }));
  mockCreate.mockImplementation(async () => "refused");
  mockRefresh.mockImplementation(async () => { mockUser = { ...mockUser, role: "trainer" }; return mockUser; });
  try {
    const view = render(<MemoryRouter><BarnAccess /></MemoryRouter>);
    await userEvent.type(await screen.findByTestId("barn-access-name"), "Oak Hill");
    await userEvent.click(screen.getByTestId("barn-access-create-submit"));
    await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
    // The app's sign-in context renders its readers again when the account changes; the mock here is not a
    // context, so the tree is rendered again in its place.
    view.rerender(<MemoryRouter><BarnAccess /></MemoryRouter>);
    expect(await screen.findByTestId("barn-access-page")).toBeInTheDocument();
    expect(screen.queryByTestId("barn-access-create")).not.toBeInTheDocument();      // read for the trainer it now is
  } finally { mockCreate.mockReset(); }
});

// Independent review of that change. A barn that IS created moves the account into it, so every success changes
// the identity too and the page starts again. The step after it, going to the barn's setup, is then taken from the
// page that was just replaced. Here the account changes and the tree is rendered again before that step runs, the
// harder order of the two.
test("a created barn still goes to its setup when the page has started again for the account in its barn", async () => {
  api.get.mockResolvedValue({ data: access({ can_request_to_join: false }) });
  // A new element each time: React renders nothing again when it is handed the very same element.
  const tree = () => (
    <MemoryRouter initialEntries={["/barn-access"]}><Routes>
      <Route path="/barn-access" element={<BarnAccess />} />
      <Route path={SETUP_ROUTE} element={<div data-testid="setup-page" />} />
    </Routes></MemoryRouter>
  );
  const view = render(tree());
  mockRefresh.mockImplementation(async () => {
    mockUser = { ...mockUser, role: "barn_manager", barn_id: "b-new", workspace: "barn" };
    await act(async () => { view.rerender(tree()); });             // the sign-in context renders its readers again
    return mockUser;
  });
  await userEvent.type(await screen.findByTestId("barn-access-name"), "Hollow Oak");
  const firstLoads = () => api.get.mock.calls.filter(([url]) => url === "/barn-access").length;
  const before = firstLoads();
  await userEvent.click(screen.getByTestId("barn-access-create-submit"));
  expect(await screen.findByTestId("setup-page")).toBeInTheDocument();
  expect(mockRefresh).toHaveBeenCalledTimes(1);
  // The page did start again before that step: its first load was made a second time, for the account in its barn.
  expect(firstLoads()).toBe(before + 1);
});

// The same review: the page's other re-reads, after a join request is sent or withdrawn, went through its first-load
// read, which shows nothing when it fails. The request was sent or withdrawn; a failed re-read keeps the page.
test("a re-read that fails after a withdrawal leaves the page as it was", async () => {
  let fail = false;
  api.get.mockImplementation((url) => (url === "/barn-access" && fail
    ? Promise.reject({ response: { status: 503 } })
    : Promise.resolve({ data: url === "/barn-access"
      ? access({ requests: [{ id: "r1", barn_name: "Willow Creek", status: "pending" }] }) : [] })));
  mockTransitionExecute.mockImplementation(async () => { fail = true; return { data: { ok: true } }; });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/barn-access").length;
  await screen.findByTestId("barn-access-withdraw-r1");
  const before = reads();
  await userEvent.click(screen.getByTestId("barn-access-withdraw-r1"));
  await waitFor(() => expect(reads()).toBeGreaterThan(before));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve)); });     // the failed reads have been handled
  expect(screen.getByTestId("barn-access-page")).toBeInTheDocument();
  expect(screen.getByTestId("barn-access-requests")).toBeInTheDocument();
});

test("a re-read that fails after a request is sent leaves the page as it was", async () => {
  let fail = false;
  api.get.mockImplementation((url) => (url === "/barn-access" && fail
    ? Promise.reject({ response: { status: 503 } })
    : Promise.resolve({ data: url === "/barn-access" ? access() : [{ id: "b1", name: "Willow Creek", facility_type: "boarding" }] })));
  mockTransitionExecute.mockImplementation(async () => { fail = true; return { data: { ok: true } }; });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/barn-access").length;
  await userEvent.type(await screen.findByTestId("barn-access-query"), "willow");
  await userEvent.click(screen.getByTestId("barn-access-search"));
  const before = reads();
  await userEvent.click(await screen.findByTestId("barn-access-ask-b1"));
  await waitFor(() => expect(reads()).toBeGreaterThan(before));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve)); });     // the failed reads have been handled
  expect(screen.getByTestId("barn-access-page")).toBeInTheDocument();
  expect(screen.getByTestId("barn-access-create")).toBeInTheDocument();
});
