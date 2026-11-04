// FF-26-R002, R003: the provider's Visits and requests page, against what the real routes return
// (__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import ProviderVisits from "./ProviderVisits";
import routes from "./__fixtures__/provider_visit_routes.json";
import { timingLabel } from "../lib/providerVisits";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const VISITS = "/service-provider/visits";
const REQUESTS = "/service-provider/visit-requests";
const CENTER = "/service-provider/operating-center";
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const premium = () => refused(403, routes.premium_refusal.detail);
const serve = (answers = {}) => api.get.mockImplementation((url) => {
  const body = { [VISITS]: routes.visits, [REQUESTS]: routes.requests, [CENTER]: routes.center, ...answers }[url];
  return body instanceof Error ? Promise.reject(body) : Promise.resolve({ data: body });
});
const show = () => render(<MemoryRouter><ProviderVisits /></MemoryRouter>);
const byStatus = (status) => routes.requests.items.find((row) => row.status === status);
const byService = (service) => routes.requests.items.find((row) => row.service === service);
const spring = byService("Spring vaccinations");
const freeCenter = { ...routes.center, entitlements: { capabilities: routes.free_capabilities } };
const byState = (state) => routes.visits.items.find((row) => row.state === state);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  jest.clearAllMocks();
  mockCurrent = true;
  mockContext.locked = false;
  // The fixture's dates are fixed, so "now" stays at the moment it was recorded.
  jest.spyOn(Date, "now").mockReturnValue(Date.parse(spring.created_at));
});
afterEach(() => { jest.restoreAllMocks(); });

test("each request says where it stands, and the one that needs an answer comes first", async () => {
  serve();
  show();
  const list = await screen.findByTestId("provider-visit-requests");
  const open = routes.requests.items.filter((row) => row.status === "open").map((row) => `visit-request-${row.id}`);
  expect(within(list).getAllByRole("listitem").slice(0, 2).map((row) => row.getAttribute("data-testid")).sort()).toEqual([...open].sort());
  const expected = { open: "Needs your answer", accepted: "Accepted", declined: "Declined", withdrawn: "Withdrawn by the client", expired: "Expired" };
  for (const [status, label] of Object.entries(expected)) {
    expect(within(screen.getByTestId(`visit-request-${byStatus(status).id}`)).getByText(label)).toBeInTheDocument();
  }
  const row = screen.getByTestId(`visit-request-${spring.id}`);
  expect(row).toHaveTextContent("Spring vaccinations");
  expect(row).toHaveTextContent("Bella");
  expect(row).toHaveTextContent(`Preferred: ${timingLabel(spring.preferred_timing)}`);
  expect(row).toHaveTextContent("Answer by");
  expect(row).toHaveTextContent("Please call the barn first.");
  expect(row).toHaveTextContent(`From ${spring.requested_by_name}`);
  expect(screen.getByTestId(`visit-request-${byStatus("declined").id}`)).toHaveTextContent("Your reason: I'm away that week.");
});

test("only an open request can be answered", async () => {
  serve();
  show();
  await screen.findByTestId("provider-visit-requests");
  for (const status of ["accepted", "declined", "withdrawn", "expired"]) {
    const id = byStatus(status).id;
    expect(screen.queryByTestId(`visit-request-accept-${id}`)).toBeNull();
    expect(screen.queryByTestId(`visit-request-decline-${id}`)).toBeNull();
    expect(screen.getByTestId(`visit-request-${id}`)).not.toHaveTextContent("Answer by");
  }
});

test("accepting sends once, then shows what is true now", async () => {
  serve();
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  const id = spring.id;
  const button = await screen.findByTestId(`visit-request-accept-${id}`);
  fireEvent.click(button);
  fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${REQUESTS}/${id}/accept`, {}, mockConfig);
  expect(button).toBeDisabled();
  const before = api.get.mock.calls.length;
  finish({ data: routes.accept });
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
  expect(toast.success).toHaveBeenCalledWith("Accepted. The visit is planned.");
});

test("a request naming a horse the provider no longer holds is counted, and can only be declined", async () => {
  serve();
  show();
  const gone = byService("Herd check");
  const row = await screen.findByTestId(`visit-request-${gone.id}`);
  expect(gone.horse_names).toContain("Dusty");   // the server still returns the stored name
  expect(row).toHaveTextContent("Bella and 1 more");
  expect(row).not.toHaveTextContent("Dusty");
  expect(screen.getByTestId(`visit-request-blocked-${gone.id}`)).toHaveTextContent("no longer have access to every horse");
  expect(screen.queryByTestId(`visit-request-accept-${gone.id}`)).toBeNull();
  expect(screen.getByTestId(`visit-request-decline-${gone.id}`)).toBeInTheDocument();
});

test("a request whose preferred time has gone can only be declined, so no visit starts out missed", async () => {
  serve({ [REQUESTS]: { items: [{ ...spring, preferred_timing: { mode: "day", day: "2020-01-02" } }] } });
  show();
  expect(await screen.findByTestId(`visit-request-blocked-${spring.id}`)).toHaveTextContent("preferred time has passed");
  expect(screen.queryByTestId(`visit-request-accept-${spring.id}`)).toBeNull();
  expect(screen.getByTestId(`visit-request-decline-${spring.id}`)).toBeInTheDocument();
});

test("without the names Accept stays, because only the server can say", async () => {
  serve({ [CENTER]: refused(500) });
  show();
  expect(await screen.findByTestId(`visit-request-accept-${spring.id}`)).toBeInTheDocument();
  expect(screen.getByTestId(`visit-request-${spring.id}`)).toHaveTextContent("1 horse");
});

test("with the visit list off, a request says why it can only be declined", async () => {
  serve({ [VISITS]: refused(404, "Not found") });
  show();
  expect(await screen.findByTestId(`visit-request-blocked-${spring.id}`)).toHaveTextContent("can't accept requests right now");
  expect(screen.queryByTestId(`visit-request-accept-${spring.id}`)).toBeNull();
});

test("the free plan is told once why it can't accept, on the card and not on each row", async () => {
  serve({ [CENTER]: freeCenter });
  show();
  await screen.findByTestId("provider-visits-locked");
  expect(screen.queryByTestId(`visit-request-blocked-${spring.id}`)).toBeNull();
});

test("nothing promises a decline when there are no requests on screen", async () => {
  serve({ [CENTER]: freeCenter, [REQUESTS]: refused(404, "Not found") });
  show();
  const card = await screen.findByTestId("provider-visits-locked");
  expect(card).toHaveTextContent("part of the Provider plan");
  expect(card).not.toHaveTextContent("decline");
});

test("a barn group visit says so", async () => {
  serve({ [REQUESTS]: { items: [{ ...spring, source: { kind: "care_group_visit", id: "g1" } }] } });
  show();
  expect(await screen.findByTestId(`visit-request-${spring.id}`)).toHaveTextContent(`From ${spring.requested_by_name}, for a barn group visit`);
});

test("one answer at a time, across requests", async () => {
  const first = spring;
  serve({ [REQUESTS]: { items: [first, { ...first, id: "pvr_second" }] } });
  api.post.mockReturnValueOnce(new Promise(() => {}));
  show();
  fireEvent.click(await screen.findByTestId(`visit-request-accept-${first.id}`));
  expect(screen.getByTestId("visit-request-accept-pvr_second")).toBeDisabled();
  expect(screen.getByTestId("visit-request-decline-pvr_second")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("declining needs a reason, and sends it trimmed", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: routes.decline });
  show();
  const id = spring.id;
  fireEvent.click(await screen.findByTestId(`visit-request-decline-${id}`));
  const send = screen.getByTestId(`visit-request-decline-send-${id}`);
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "   " } });
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "  Away that week. " } });
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${REQUESTS}/${id}/decline`, { reason: "Away that week." }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Declined."));
});

test("keeping a request takes the form away and sends nothing", async () => {
  serve();
  show();
  const id = spring.id;
  fireEvent.click(await screen.findByTestId(`visit-request-decline-${id}`));
  fireEvent.click(screen.getByText("Keep the request"));
  expect(screen.queryByTestId(`visit-request-decline-form-${id}`)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a failed decline keeps what was typed, and never shows a transport message", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(500, undefined));
  show();
  const id = spring.id;
  fireEvent.click(await screen.findByTestId(`visit-request-decline-${id}`));
  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "Away." } });
  fireEvent.click(screen.getByTestId(`visit-request-decline-send-${id}`));
  const notice = await screen.findByTestId("provider-visits-notice");
  expect(notice).toHaveTextContent("That could not be saved. Try again.");
  expect(notice).not.toHaveTextContent("status code");
  expect(screen.getByLabelText(/Reason/)).toHaveValue("Away.");
});

test("a request that closed meanwhile says so and reloads", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This request is no longer open."));
  show();
  const button = await screen.findByTestId(`visit-request-accept-${spring.id}`);
  const before = api.get.mock.calls.length;
  fireEvent.click(button);
  expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("This request is no longer open.");
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
});

test("a decline that lost a race says so and reloads", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This request is no longer open."));
  show();
  fireEvent.click(await screen.findByTestId(`visit-request-decline-${spring.id}`));
  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "Away." } });
  const before = api.get.mock.calls.length;
  fireEvent.click(screen.getByTestId(`visit-request-decline-send-${spring.id}`));
  expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("no longer open");
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
});

test("a Premium refusal on accept shows the server's words, then what the plan allows now", async () => {
  serve();
  api.post.mockRejectedValueOnce(premium());
  show();
  const button = await screen.findByTestId(`visit-request-accept-${spring.id}`);
  serve({ [VISITS]: premium() });
  fireEvent.click(button);
  expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent(routes.premium_refusal.detail.message);
  expect(await screen.findByTestId("provider-visits-locked")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByTestId(`visit-request-accept-${spring.id}`)).toBeNull());
});

test("a grant lost while the page was open reloads rather than offering Accept again", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(404, "Horse not found"));
  show();
  const button = await screen.findByTestId(`visit-request-accept-${spring.id}`);
  const before = api.get.mock.calls.length;
  fireEvent.click(button);
  expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("Horse not found");
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
});

test("a failed reload after a good answer keeps what was on the page", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: routes.accept });
  show();
  const button = await screen.findByTestId(`visit-request-accept-${spring.id}`);
  serve({ [VISITS]: new Error("Network Error"), [REQUESTS]: new Error("Network Error") });
  fireEvent.click(button);
  expect(await screen.findByTestId("provider-visits-failed")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalled();
  expect(screen.getByTestId("provider-visits")).toBeInTheDocument();
  expect(screen.getByTestId("provider-visit-requests")).toBeInTheDocument();
});

test("each visit shows its state, timing and how far it has got", async () => {
  serve();
  show();
  await screen.findByTestId("provider-visits");
  const expected = { planned: "Planned", missed: "Missed", in_progress: "In progress", recorded_with_unresolved: "Work remaining", completed: "Completed", cancelled: "Cancelled" };
  for (const [state, label] of Object.entries(expected)) {
    const row = screen.getByTestId(`provider-visit-${byState(state).id}`);
    expect(within(row).getByText(label)).toBeInTheDocument();
    expect(row).toHaveTextContent(timingLabel(byState(state).timing));
  }
  expect(screen.getByTestId(`provider-visit-${byState("recorded_with_unresolved").id}`)).toHaveTextContent("0 of 2 done, 1 with work remaining");
  expect(screen.getByTestId(`provider-visit-${byState("planned").id}`)).not.toHaveTextContent("done");
});

test("a horse the provider no longer holds is counted, never named or guessed", async () => {
  serve();
  show();
  await screen.findByTestId("provider-visits");
  const row = screen.getByTestId(`provider-visit-${byState("recorded_with_unresolved").id}`);
  expect(row).toHaveTextContent("Bella and 1 more");
  expect(row).not.toHaveTextContent("Dusty");
});

test("without the names, horses are counted", async () => {
  serve({ [CENTER]: refused(500) });
  show();
  await screen.findByTestId("provider-visits");
  expect(screen.getByTestId(`provider-visit-${byState("recorded_with_unresolved").id}`)).toHaveTextContent("2 horses");
  expect(screen.getByTestId("provider-visit-" + routes.visits.items.find((row) => row.service === "Recheck").id)).toHaveTextContent("1 horse");
  expect(screen.queryByTestId("provider-visits-failed")).toBeNull();
});

test("the free plan never asks for the visit list, so it writes no denied audit row", async () => {
  serve({ [CENTER]: freeCenter, [VISITS]: premium() });
  show();
  expect(await screen.findByTestId("provider-visits-locked")).toHaveTextContent("part of the Provider plan");
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(VISITS);
});

test("a capability not yet available says so, and promises no upgrade", async () => {
  serve({ [CENTER]: { ...routes.center, entitlements: { capabilities: { client_notes: "disabled_pending_verification" } } } });
  show();
  expect(await screen.findByTestId("provider-visits-locked")).toHaveTextContent("isn't available yet");
  expect(screen.getByTestId("provider-visits-locked")).not.toHaveTextContent("Provider plan");
});

test("the free plan can still decline, but is not offered what it can't do", async () => {
  serve({ [CENTER]: freeCenter });
  show();
  const id = spring.id;
  expect(await screen.findByTestId("provider-visits-locked")).toHaveTextContent("You can still decline a request.");
  expect(screen.queryByTestId("provider-visits")).toBeNull();
  expect(screen.queryByTestId(`visit-request-accept-${id}`)).toBeNull();
  expect(screen.getByTestId(`visit-request-decline-${id}`)).toBeInTheDocument();
  expect(screen.queryByTestId("provider-visits-failed")).toBeNull();
});

test("a list whose switch is off stays away; with both off the page says so", async () => {
  serve({ [REQUESTS]: refused(404, "Not found") });
  const first = show();
  await screen.findByTestId("provider-visits");
  expect(screen.queryByTestId("provider-visit-requests")).toBeNull();
  first.unmount();
  serve({ [REQUESTS]: refused(404, "Not found"), [VISITS]: refused(404, "Not found") });
  show();
  expect(await screen.findByTestId("provider-visits-off")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-visits-failed")).toBeNull();
});

test("a failed list says so and can be tried again, rather than reading as empty", async () => {
  serve({ [REQUESTS]: new Error("Network Error") });
  show();
  expect(await screen.findByTestId("provider-visits-failed")).not.toHaveTextContent("Network");
  expect(screen.queryByText("No requests from clients yet.")).toBeNull();
  expect(screen.queryByTestId("provider-visits-off")).toBeNull();
  serve();
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("provider-visit-requests")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-visits-failed")).toBeNull();
});

test("empty lists say what comes next", async () => {
  serve({ [VISITS]: { items: [] }, [REQUESTS]: { items: [] } });
  show();
  expect(await screen.findByText("No requests from clients yet.")).toBeInTheDocument();
  expect(screen.getByText("No visits yet. A request you accept appears here.")).toBeInTheDocument();
});

test("a reply for someone who has since changed is dropped", async () => {
  serve();
  show();
  mockCurrent = false;
  await settle();
  expect(screen.queryByTestId("provider-visit-requests")).toBeNull();
});

test("if the center can't say, the server's refusal still locks the list", async () => {
  serve({ [CENTER]: refused(500), [VISITS]: premium() });
  show();
  expect(await screen.findByTestId("provider-visits-locked")).toHaveTextContent(`Planning visits: ${routes.premium_refusal.detail.message}`);
  expect(screen.queryByTestId("provider-visits-failed")).toBeNull();
});

test("a sealed session says to sign in again, rather than loading for ever", async () => {
  serve();
  mockContext.locked = true;
  mockCurrent = false;
  show();
  expect(await screen.findByTestId("provider-visits-sealed")).toBeInTheDocument();
  await settle();
  expect(api.get).not.toHaveBeenCalled();
});

test("a notice tapped while already here shows what is true now", async () => {
  serve();
  const Jump = () => { const go = useNavigate(); return <button type="button" onClick={() => go("/service-provider/visit-requests")}>jump</button>; };
  render(<MemoryRouter initialEntries={["/service-provider/visits"]}><Jump /><ProviderVisits /></MemoryRouter>);
  await screen.findByTestId("provider-visit-requests");
  const before = api.get.mock.calls.length;
  fireEvent.click(screen.getByText("jump"));
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
});

test("only the newest load lands", async () => {
  serve({ [REQUESTS]: new Error("Network Error") });
  show();
  const again = await screen.findByText("Try again");
  let slow;
  api.get.mockImplementation((url) => (url === REQUESTS ? new Promise((resolve) => { slow = resolve; }) : Promise.resolve({ data: url === VISITS ? routes.visits : routes.center })));
  fireEvent.click(again);
  await waitFor(() => expect(slow).toBeDefined());
  serve();
  fireEvent.click(again);
  expect(await screen.findByTestId(`visit-request-${spring.id}`)).toBeInTheDocument();
  await act(async () => { slow({ data: { items: [] } }); await settle(); });   // the first load, answering last
  expect(screen.getByTestId(`visit-request-${spring.id}`)).toBeInTheDocument();
});

test("there is a way back to the Service Provider Center", async () => {
  serve();
  show();
  expect(await screen.findByTestId("provider-visits-back")).toHaveAttribute("href", "/dashboard/service-provider");
});
