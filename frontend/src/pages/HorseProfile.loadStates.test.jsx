import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { sealRecovery } from "../lib/recoveryLifecycle";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

// FF-01-R010: loading, a failed read, an empty read and a horse that is not available each say so.
let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (v) => String(v),
  money: (v) => String(v),
}));
// Child panels read their own data; stub them so these tests cover only the page's reads.
const stub = (name) => () => <div data-testid={`stub-${name}`} />;
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: stub("tack") }));
jest.mock("../components/EquipmentComparisonCard", () => stub("equipment"));
jest.mock("../components/TackRecommendationsCard", () => ({ TrainerTackCard: stub("trainer-tack") }));
jest.mock("../components/RecurringSuppliesCard", () => ({ StaffSuppliesCard: stub("supplies") }));
jest.mock("./HorseStays", () => ({ ArrivalEntryLink: stub("arrival") }));
jest.mock("../components/BackLink", () => stub("back"));
jest.mock("../components/CuratedTimeline", () => stub("timeline"));
jest.mock("../components/HorseOwnerUpdates", () => stub("updates"));
jest.mock("../components/LeaseeGrantsPanel", () => stub("leasee"));
jest.mock("../components/HorseLedgerAccessPanel", () => stub("ledger"));
jest.mock("../components/HorseRelationshipsPanel", () => stub("relationships"));
jest.mock("../components/StallRestPanel", () => stub("stall-rest"));
jest.mock("../components/HorseFeedPanel", () => stub("feed"));
jest.mock("../components/HorseIdentityPanel", () => ({ onChanged }) => (
  <button type="button" onClick={onChanged} data-testid="identity-changed">Changed</button>
));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const notFound = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404 } }));
const offline = () => Promise.reject(new Error("Network Error"));

// routes: path prefix -> a function returning the response promise; anything else is an empty list.
const serve = (routes) => api.get.mockImplementation((url) => {
  const hit = Object.keys(routes).find((prefix) => url.startsWith(prefix));
  return hit ? routes[hit]() : Promise.resolve({ data: [] });
});
const mount = () => render(
  <MemoryRouter initialEntries={["/horses/h-1"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockReset();
});

test("a horse outside the active barn (404) says it is not available instead of loading forever", async () => {
  serve({ "/horses/h-1": notFound });
  mount();
  expect(await screen.findByText("This horse isn't available to you")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-loading")).not.toBeInTheDocument();
});

test("a failed record read says so and offers a retry; it never reads as no records", async () => {
  let medsCalls = 0;
  serve({
    "/horses/h-1": () => Promise.resolve({ data: HORSE }),
    "/medications": () => (++medsCalls === 1 ? offline() : Promise.resolve({ data: [{ id: "m1", name: "Bute", dosage: "1g", frequency: "daily", route: "oral" }] })),
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-medications"));
  expect(await screen.findByTestId("horse-list-failed")).toBeInTheDocument();
  expect(screen.queryByText("No records yet.")).not.toBeInTheDocument();

  const before = api.get.mock.calls.length;
  fireEvent.click(screen.getByTestId("horse-list-retry"));
  expect(await screen.findByText("Bute")).toBeInTheDocument();
  // The retry is reads only.
  expect(api.get.mock.calls.length).toBeGreaterThan(before);
  expect(api.post).not.toHaveBeenCalled();
});

test("a record list shows loading until its read answers, then an empty read says no records", async () => {
  let answer;
  serve({
    "/horses/h-1": () => Promise.resolve({ data: HORSE }),
    "/vet-records": () => new Promise((resolve) => { answer = resolve; }),
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-health"));
  expect(screen.getByTestId("horse-list-loading")).toBeInTheDocument();
  expect(screen.queryByText("No records yet.")).not.toBeInTheDocument();
  answer({ data: [] });
  expect(await screen.findByText("No records yet.")).toBeInTheDocument();
});

test("a behavior flag says it is one in words, beside the plain stall label", async () => {
  serve({ "/horses/h-1": () => Promise.resolve({ data: { ...HORSE, stall: "Stall 12", behavior_flags: ["kicks", "food_aggression"] } }) });
  mount();
  expect(await screen.findByText("Behavior: kicks")).toHaveAttribute("data-tone", "warning");
  expect(screen.getByText("Behavior: food aggression")).toBeInTheDocument();
  expect(screen.getByText("Stall 12")).toHaveAttribute("data-tone", "neutral");
});

test("the overview's recent wellness shows a failed read rather than nothing", async () => {
  serve({ "/horses/h-1": () => Promise.resolve({ data: HORSE }), "/wellness": offline });
  mount();
  await screen.findByText("Bella");
  expect(await screen.findByTestId("horse-list-failed")).toBeInTheDocument();
});

test.each([
  ["the horse is no longer available (404)", notFound, "This horse isn't available to you"],
  ["the network fails", offline, "This horse could not be loaded."],
])("after a change, a failed re-read when %s says so instead of loading forever", async (_label, failure, message) => {
  let horseCalls = 0;
  serve({ "/horses/h-1": () => (++horseCalls === 1 ? Promise.resolve({ data: HORSE }) : failure()) });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-identity"));
  fireEvent.click(screen.getByTestId("identity-changed"));
  expect(await screen.findByText(message)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByTestId("horse-loading")).not.toBeInTheDocument());
});

test("an expired horse link offers a way back to the horse list as well as home", async () => {
  serve({ "/horses/h-1": notFound });
  mount();
  expect(await screen.findByTestId("unavailable-feature-home")).toHaveAttribute("href", "/horses");
  expect(screen.getByTestId("unavailable-home")).toBeInTheDocument();
});

test("a horse read that fails on the network says so, and Try again reads it again", async () => {
  let horseCalls = 0;
  serve({ "/horses/h-1": () => (++horseCalls === 1 ? offline() : Promise.resolve({ data: HORSE })) });
  mount();
  expect(await screen.findByText("This horse could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-loading")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-retry"));
  expect(await screen.findByText("Bella")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

// The late answer itself is dropped by the capture()/current() guard; that drop cannot be seen in the
// DOM, because a locked page returns before rendering the horse. This pins what the reader sees.
test("a context lock while the horse is loading shows sign-in, and stays there when the late answer lands", async () => {
  let answer;
  serve({ "/horses/h-1": () => new Promise((resolve) => { answer = resolve; }) });
  mount();
  expect(await screen.findByTestId("horse-loading")).toBeInTheDocument();
  await act(async () => { await sealRecovery(); });
  expect(screen.getByText("Sign in again to view this horse.")).toBeInTheDocument();
  await act(async () => { answer({ data: HORSE }); });
  expect(screen.queryByText("Bella")).not.toBeInTheDocument();
  expect(screen.getByText("Sign in again to view this horse.")).toBeInTheDocument();
});

test("FF-06-R002: a trainer has the Identity tab only while the server offers identity changes", async () => {
  mockUser = { id: "t-1", role: "trainer", barn_id: "barn-a" };
  serve({ "/horses/h-1/identity/authority": notFound, "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  const { unmount } = mount();
  await screen.findByText("Bella");
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/horses/h-1/identity/authority")).toBe(true));
  expect(screen.queryByTestId("tab-identity")).not.toBeInTheDocument();
  unmount();
  serve({ "/horses/h-1/identity/authority": () => Promise.resolve({ data: { authority: {} } }), "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mount();
  expect(await screen.findByTestId("tab-identity")).toBeInTheDocument();
});

test("FF-06-R002: a tab chosen before the server answers stays chosen", async () => {
  mockUser = { id: "t-1", role: "trainer", barn_id: "barn-a" };
  let answer;
  api.get.mockImplementation((url) => {
    if (url === "/horses/h-1/identity/authority") return new Promise((resolve) => { answer = resolve; });
    if (url.startsWith("/medications")) return Promise.resolve({ data: [{ id: "m1", name: "Bute", dosage: "1g", frequency: "daily", route: "oral" }] });
    return url === "/horses/h-1" ? Promise.resolve({ data: HORSE }) : Promise.resolve({ data: [] });
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-medications"));
  expect(await screen.findByText("Bute")).toBeInTheDocument();
  await act(async () => { answer({ data: { authority: {} } }); });
  expect(await screen.findByTestId("tab-identity")).toBeInTheDocument();
  expect(screen.getByText("Bute")).toBeInTheDocument();   // still on Medications
});


function Where() {
  const { search } = useLocation();
  return <div data-testid="where">{search}</div>;
}

const mountAt = (path) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/horses/:id" element={<><HorseProfile /><Where /></>} /></Routes>
  </MemoryRouter>,
);

test("FF-06-R009: a tab is part of the address, so a link can open it and Back keeps it", async () => {
  serve({ "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=relationships");
  expect(await screen.findByTestId("stub-relationships")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("tab-timeline"));
  expect(screen.getByTestId("where")).toHaveTextContent("?tab=timeline");
  expect(await screen.findByTestId("stub-timeline")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("tab-overview"));
  expect(screen.getByTestId("where")).toBeEmptyDOMElement();
});

test("FF-06-R009: a link to a tab this person can't open says so over the overview, with a way to the overview", async () => {
  mockUser = { id: "g-1", role: "groom", barn_id: "barn-a" };
  serve({ "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=identity");
  const notice = await screen.findByTestId("horse-tab-unavailable");
  expect(notice).toHaveTextContent("That part of this horse's page isn't available to you.");
  expect(screen.getByTestId("stub-stall-rest")).toBeInTheDocument();   // the overview, which they may see
  expect(screen.queryByTestId("tab-identity")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-tab-unavailable-overview"));
  expect(screen.getByTestId("where")).toBeEmptyDOMElement();
  expect(screen.queryByTestId("horse-tab-unavailable")).not.toBeInTheDocument();
});

test("FF-06-R009: a link to a tab that doesn't exist says so too", async () => {
  serve({ "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=nonsense");
  expect(await screen.findByTestId("horse-tab-unavailable")).toBeInTheDocument();
});

test("FF-06-R009: a trainer's Identity link waits for the server's answer before saying anything", async () => {
  mockUser = { id: "t-1", role: "trainer", barn_id: "barn-a" };
  let answer;
  serve({ "/horses/h-1/identity/authority": () => new Promise((resolve) => { answer = resolve; }),
          "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=identity");
  await screen.findByText("Bella");
  expect(screen.queryByTestId("horse-tab-unavailable")).not.toBeInTheDocument();
  await act(async () => { answer({ data: { authority: {} } }); });
  expect(await screen.findByTestId("tab-identity")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-tab-unavailable")).not.toBeInTheDocument();
});

test("FF-06-R009: a trainer whose Identity check fails is told it couldn't be loaded, never that it isn't theirs", async () => {
  mockUser = { id: "t-1", role: "trainer", barn_id: "barn-a" };
  let calls = 0;
  serve({ "/horses/h-1/identity/authority": () => (++calls === 1 ? offline() : Promise.resolve({ data: { authority: {} } })),
          "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=identity");
  expect(await screen.findByTestId("horse-tab-failed")).toHaveTextContent("couldn't be loaded");
  expect(screen.queryByTestId("horse-tab-unavailable")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-tab-failed-retry"));
  expect(await screen.findByTestId("tab-identity")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-tab-failed")).not.toBeInTheDocument();
});

test("FF-06-R009: a trainer the server doesn't offer Identity to is told the tab isn't available", async () => {
  mockUser = { id: "t-1", role: "trainer", barn_id: "barn-a" };
  serve({ "/horses/h-1/identity/authority": notFound, "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=identity");
  expect(await screen.findByTestId("horse-tab-unavailable")).toBeInTheDocument();
});

test("FF-07-R009: management reaches the horse's transfers from its page", async () => {
  serve({ "/horses/h-1": () => Promise.resolve({ data: HORSE }) });
  mountAt("/horses/h-1?tab=owner");
  expect(await screen.findByTestId("horse-transfers-link")).toHaveAttribute("href", "/horse-transfers?horse_id=h-1");
});

test("C54: an order with no route shows only what was entered", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => {
    if (url.startsWith("/medications")) return Promise.resolve({ data: [{ id: "m2", name: "Bute", dosage: "1 g", frequency: "daily", route: null }] });
    return url === "/horses/h-1" ? Promise.resolve({ data: HORSE }) : Promise.resolve({ data: [] });
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-medications"));
  expect(await screen.findByText("1 g · daily")).toBeInTheDocument();
  expect(screen.queryByText(/undefined|null/)).toBeNull();
});

test("C54 quick entry: an order saved from the Medications tab is listed there at once", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => {
    if (url === "/care/order-entry") return Promise.resolve({ data: { can_order: true, dosage_pattern: "^\\s*\\d+\\s*g\\s*$" } });
    if (url.startsWith("/medications")) return Promise.resolve({ data: [{ id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" }] });
    return url === "/horses/h-1" ? Promise.resolve({ data: HORSE }) : Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: { id: "m2", name: "Banamine", dosage: "5 g", frequency: "once" } });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-medications"));
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  fireEvent.change(screen.getByLabelText("Medicine"), { target: { value: "Banamine" } });
  fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "5 g" } });
  fireEvent.change(screen.getByLabelText("How often"), { target: { value: "once" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ horse_id: "h-1", name: "Banamine" }));
  expect(screen.getByText("5 g · once")).toBeInTheDocument();
  expect(screen.getByText("Bute")).toBeInTheDocument();   // the orders already there stay
});

test("FF-10-R010: an order a save sent again returns is listed once, not twice", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => {
    if (url === "/care/order-entry") return Promise.resolve({ data: { can_order: true, dosage_pattern: "^\\s*\\d+\\s*g\\s*$" } });
    if (url.startsWith("/medications")) return Promise.resolve({ data: [{ id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" }] });
    return url === "/horses/h-1" ? Promise.resolve({ data: HORSE }) : Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: { id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" } });   // the order it made before
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-medications"));
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  fireEvent.change(screen.getByLabelText("Medicine"), { target: { value: "Bute" } });
  fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "1 g" } });
  fireEvent.change(screen.getByLabelText("How often"), { target: { value: "daily" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(screen.getByText("Bute saved as an order.")).toBeInTheDocument();
  expect(screen.getAllByText("1 g · daily")).toHaveLength(1);
});

test("3b: a marking made on this horse's Health tab names this horse, whichever horse the visit is stored under", async () => {
  api.post.mockResolvedValue({ data: {} });
  serve({
    "/horses/h-1": () => Promise.resolve({ data: HORSE }),
    "/vet-records": () => Promise.resolve({ data: [{ id: "v1", horse_id: "h-2", horse_ids: ["h-2", "h-1"], title: "Floats",
      date: "2026-11-03", vet_name: "Dr Ames", can_correct: true, can_apply: "all" }] }),
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-health"));
  fireEvent.click(await screen.findByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/marking", expect.objectContaining({ horse_id: "h-1" })));
});

test("FF-06-R008-A: the Health and Injuries tabs show each entry's label, history and Correct, and a removed one as one line", async () => {
  serve({
    "/horses/h-1": () => Promise.resolve({ data: HORSE }),
    "/vet-records": () => Promise.resolve({ data: [
      { id: "v1", horse_id: "h-1", title: "Lameness re-check", date: "2026-11-03", vet_name: "Dr Ames", correction_state: "corrected", can_correct: true,
        corrections: [{ kind: "corrected", corrected_at: "2026-11-03", before: { title: "Lameness exam" }, after: { title: "Lameness re-check" } }] },
      { id: "w1", horse_id: "h-1", correction_state: "wrong_horse" }] }),
    "/injuries": () => Promise.resolve({ data: [{ id: "i1", horse_id: "h-1", title: "Heel cut", status: "active", correction_state: "corrected",
      can_correct: true, corrections: [{ kind: "corrected", corrected_at: "2026-11-04", before: { severity: "mild" }, after: { severity: "moderate" } }] }] }),
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-health"));
  expect(await screen.findByTestId("correction-label-v1")).toHaveTextContent("Corrected");
  expect(screen.getByTestId("correct-v1")).toBeInTheDocument();
  expect(screen.getByTestId("correction-history-toggle-v1")).toBeInTheDocument();
  expect(screen.getByText("An entry was removed: recorded on the wrong horse.")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("tab-injuries"));
  expect(await screen.findByTestId("correction-label-i1")).toHaveTextContent("Corrected");
  expect(screen.getByTestId("correct-i1")).toBeInTheDocument();
  expect(screen.getByTestId("correction-history-toggle-i1")).toBeInTheDocument();
});

test("FF-06-R008-B: the Health and Injuries tabs show each entry's open correction request beside it", async () => {
  serve({
    "/horses/h-1": () => Promise.resolve({ data: HORSE }),
    "/vet-records": () => Promise.resolve({ data: [{ id: "v1", horse_id: "h-1", title: "Lameness exam", date: "2026-11-02", vet_name: "Dr Ames", can_correct: true }] }),
    "/injuries": () => Promise.resolve({ data: [{ id: "i1", horse_id: "h-1", title: "Heel cut", status: "active", can_correct: true }] }),
    "/clinical-correction-requests": () => Promise.resolve({ data: { requests: [
      { id: "ccr_1", collection: "vet_records", record_id: "v1", kind: "typed_wrong", changes: { title: "Lameness re-check" }, reason: "The invoice",
        status: "pending", can_decide: true, requested_by_name: "Owner O", requested_as: "owner", attachments: [] },
      { id: "ccr_2", collection: "injuries", record_id: "i1", kind: "marking", state: "duplicate", reason: "Entered twice",
        status: "pending", can_decide: true, requested_by_name: "Owner O", requested_as: "owner", attachments: [] }] } }),
  });
  mount();
  await screen.findByText("Bella");
  fireEvent.click(screen.getByTestId("tab-health"));
  expect(await screen.findByTestId("correction-requests-v1")).toHaveTextContent("Title: Lameness re-check");
  fireEvent.click(screen.getByTestId("tab-injuries"));
  expect(await screen.findByTestId("correction-requests-i1")).toHaveTextContent("Mark it as duplicate");
});
