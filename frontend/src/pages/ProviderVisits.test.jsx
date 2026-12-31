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
const mockContext = { capture: mockCapture, requestConfig: mockConfig, locked: false, user: { role: "veterinarian" } };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const VISITS = "/service-provider/visits";
const REQUESTS = "/service-provider/visit-requests";
const CENTER = "/service-provider/operating-center";
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const premium = () => refused(403, routes.premium_refusal.detail);
const serve = (answers = {}) => api.get.mockImplementation((url) => {
  // GET /subscriptions/me says whether the web Checkout would open; a plan link shows only when it says so.
  const body = { [VISITS]: routes.visits, [REQUESTS]: routes.requests, [CENTER]: routes.center, "/subscriptions/me": { checkout_open: true },
    ...answers }[url];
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
  const expected = { open: "Needs your answer", accepted: "Accepted", declined: "Declined", withdrawn: "No longer open", expired: "Expired" };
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

test("a request that ended without an answer says it is no longer open, and can't be answered", async () => {
  const ended = { ...spring, id: "pvr_ended", status: "withdrawn" };
  serve({ "/service-provider/visit-requests": { items: [ended] } });
  show();
  const row = await screen.findByTestId("visit-request-pvr_ended");
  expect(row).toHaveTextContent("No longer open");
  expect(screen.queryByTestId("visit-request-accept-pvr_ended")).toBeNull();
  expect(screen.queryByTestId("visit-request-decline-pvr_ended")).toBeNull();
});

test("a request from someone whose account was deleted reads whole: no name of theirs, no note, nothing blank", async () => {
  const cleared = { ...spring, id: "pvr_cleared", status: "withdrawn", requested_by_name: "Deleted User", note: null, source: null };
  serve({ "/service-provider/visit-requests": { items: [cleared] } });
  show();
  const row = await screen.findByTestId("visit-request-pvr_cleared");
  expect(row).toHaveTextContent("From Deleted User");
  expect(row).toHaveTextContent("No longer open");
  expect(row).not.toHaveTextContent(/undefined|null/);
  expect(screen.queryByTestId("visit-request-accept-pvr_cleared")).toBeNull();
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
  expect(screen.getByText("No visits yet. Plan one, or accept a request.")).toBeInTheDocument();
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

test("there is a way back to Home", async () => {
  serve();
  show();
  const back = await screen.findByTestId("provider-visits-back");
  expect(back).toHaveAttribute("href", "/dashboard/service-provider");
  expect(back).toHaveTextContent(/^Home$/);
});

describe("planning a visit", () => {
  const openForm = async () => { fireEvent.click(await screen.findByTestId("plan-visit-open")); return screen.getByTestId("plan-visit-save"); };
  const fill = () => {
    fireEvent.click(screen.getByLabelText("Bella"));
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "  Spring shots " } });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-01" } });
  };

  test("can't be sent until a horse, a service and a time are given", async () => {
    serve();
    show();
    const save = await openForm();
    expect(save).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Bella"));
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "   " } });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-01" } });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "Shots" } });
    expect(save).not.toBeDisabled();
  });

  test("sends what the routes take, closes, and shows the visit", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: routes.visits.items[0] });
    show();
    await openForm();
    fill();
    const before = api.get.mock.calls.length;
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Visit planned."));
    const [url, body, config] = api.post.mock.calls[0];
    expect(url).toBe(VISITS);
    expect(config).toBe(mockConfig);
    expect(body).toEqual({ horse_ids: [routes.center.shared_horses[0].id], category: "vet", service: "Spring shots", timing: { mode: "day", day: "2026-12-01" }, operation_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/) });
    await waitFor(() => expect(screen.queryByTestId("plan-visit-form")).toBeNull());
    expect(api.get.mock.calls.length).toBeGreaterThan(before);
  });

  test("the type starts from who is planning", async () => {
    serve();
    mockContext.user = { role: "farrier" };
    show();
    await openForm();
    expect(screen.getByTestId("plan-visit-category")).toHaveValue("farrier");
    mockContext.user = { role: "veterinarian" };
  });

  test("a window and an exact time go as instants, and a backwards window is stopped", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: routes.visits.items[0] });
    show();
    const save = await openForm();
    fill();
    fireEvent.change(screen.getByTestId("visit-timing-mode"), { target: { value: "window" } });
    fireEvent.change(screen.getByTestId("visit-timing-from"), { target: { value: "2026-12-01T10:00" } });
    fireEvent.change(screen.getByTestId("visit-timing-to"), { target: { value: "2026-12-01T09:00" } });
    expect(screen.getByText("The end of the window must be after the start.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("visit-timing-to"), { target: { value: "2026-12-01T12:00" } });
    expect(save).not.toBeDisabled();
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1].timing).toEqual({ mode: "window", window_start: new Date("2026-12-01T10:00").toISOString(), window_end: new Date("2026-12-01T12:00").toISOString() });
  });

  test("a retry of the same visit reuses its id; a changed visit gets a new one", async () => {
    serve();
    api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error"));
    show();
    await openForm();
    fill();
    const send = async (times) => { fireEvent.click(screen.getByTestId("plan-visit-save")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(times)); await waitFor(() => expect(screen.getByTestId("plan-visit-save")).not.toBeDisabled()); };
    await send(1);
    await send(2);
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "Something else" } });
    await send(3);
    const ids = api.post.mock.calls.map(([, body]) => body.operation_id);
    expect(ids[0]).toBe(ids[1]);
    expect(ids[2]).not.toBe(ids[0]);
  });

  test("a refusal keeps the form and shows the server's words", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(422, "Name the service."));
    show();
    await openForm();
    fill();
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("Name the service.");
    expect(screen.getByTestId("plan-visit-service")).toHaveValue("  Spring shots ");
  });

  test("horses in two barns are stopped here, before the server has to refuse", async () => {
    const [first] = routes.center.shared_horses;
    serve({ [CENTER]: { ...routes.center, shared_horses: [{ ...first, barn_id: "barn-a" }, { id: "elsewhere", name: "Elsewhere", barn_id: "barn-b" }] } });
    show();
    const save = await openForm();
    fireEvent.click(screen.getByLabelText(first.name));
    fireEvent.click(screen.getByLabelText("Elsewhere"));
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "Shots" } });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-01" } });
    expect(screen.getByText("One visit covers horses in one barn.")).toBeInTheDocument();
    expect(save).toBeDisabled();
  });

  test("a refusal doesn't wait in the form when it is opened again", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(422, "Name the service."));
    show();
    await openForm();
    fill();
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await screen.findByTestId("provider-visits-notice");
    await waitFor(() => expect(screen.getByText("Close")).not.toBeDisabled());
    fireEvent.click(screen.getByText("Close"));
    fireEvent.click(screen.getByTestId("plan-visit-open"));
    expect(screen.queryByTestId("provider-visits-notice")).toBeNull();
  });

  test("a horse that leaves the list is never sent", async () => {
    const [first, second] = routes.center.shared_horses;
    serve();
    api.post.mockRejectedValueOnce(refused(404, "Horse not found"));
    show();
    await openForm();
    fireEvent.click(screen.getByLabelText(first.name));
    fireEvent.click(screen.getByLabelText(second.name));
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "Shots" } });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-01" } });
    serve({ [CENTER]: { ...routes.center, shared_horses: [second] } });
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await waitFor(() => expect(screen.queryByLabelText(first.name)).toBeNull());
    await waitFor(() => expect(screen.getByTestId("plan-visit-save")).not.toBeDisabled());
    api.post.mockResolvedValueOnce({ data: routes.visits.items[0] });
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1].horse_ids).toEqual([second.id]);
    expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
  });

  test("a single horse is already chosen, and no horses means no form", async () => {
    serve({ [CENTER]: { ...routes.center, shared_horses: routes.center.shared_horses.slice(0, 1) } });
    const first = show();
    await openForm();
    expect(screen.getByLabelText(routes.center.shared_horses[0].name)).toBeChecked();
    first.unmount();
    serve({ [CENTER]: { ...routes.center, shared_horses: [] } });
    show();
    await screen.findByTestId("provider-visits");
    expect(screen.queryByTestId("plan-visit-open")).toBeNull();
  });
});

describe("changing a visit", () => {
  const moved = routes.visits.items.find((row) => row.service === "Moved visit");
  const recheck = routes.visits.items.find((row) => row.service === "Recheck");
  const seen = byState("recorded_with_unresolved");

  test("what can change follows the server: results and a cancellation lock a visit", async () => {
    serve();
    show();
    await screen.findByTestId("provider-visits");
    for (const row of [byState("recorded_with_unresolved"), byState("completed"), byState("in_progress"), byState("cancelled")]) {
      expect(screen.queryByTestId(`visit-reschedule-${row.id}`)).toBeNull();
      expect(screen.queryByTestId(`visit-cancel-${row.id}`)).toBeNull();
    }
    for (const row of [recheck, byState("missed")]) {
      expect(screen.getByTestId(`visit-reschedule-${row.id}`)).toBeInTheDocument();
      expect(screen.getByTestId(`visit-cancel-${row.id}`)).toBeInTheDocument();
    }
    expect(seen.results.length).toBeGreaterThan(0);
  });

  test("a lost horse stops moving the visit but not cancelling it", async () => {
    const lost = { ...recheck, horse_ids: ["no-longer-shared"] };
    serve({ [VISITS]: { items: [lost] } });
    show();
    expect(await screen.findByTestId(`visit-cancel-${lost.id}`)).toBeInTheDocument();
    expect(screen.queryByTestId(`visit-reschedule-${lost.id}`)).toBeNull();
  });

  test("the new time starts from the old one, and sends the revision it was opened on", async () => {
    serve({ [VISITS]: { items: [{ ...recheck, revision: 7 }] } });
    api.post.mockResolvedValueOnce({ data: recheck });
    show();
    fireEvent.click(await screen.findByTestId(`visit-reschedule-${recheck.id}`));
    expect(screen.getByTestId("visit-timing-day")).toHaveValue(recheck.timing.day);
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-15" } });
    fireEvent.click(screen.getByTestId(`reschedule-save-${recheck.id}`));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${VISITS}/${recheck.id}/reschedule`, { timing: { mode: "day", day: "2026-12-15" }, reason: null, expected_revision: 7 }, mockConfig));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("New time saved."));
    await waitFor(() => expect(screen.queryByTestId(`reschedule-form-${recheck.id}`)).toBeNull());
  });

  test("cancelling sends a trimmed reason, and keeping the visit sends nothing", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: recheck });
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.click(screen.getByText("Keep the visit"));
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: " Barn closed. " } });
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${VISITS}/${recheck.id}/cancel`, { reason: "Barn closed.", expected_revision: recheck.revision }, mockConfig));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Visit cancelled."));
  });

  test("a visit that changes under an open form starts again from what is true now", async () => {
    serve({ [VISITS]: { items: [recheck, moved] } });
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-reschedule-${recheck.id}`));
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-15" } });
    const newer = { ...recheck, revision: 9, timing: { mode: "day", day: "2026-12-20" } };
    serve({ [VISITS]: { items: [newer, moved] } });
    fireEvent.click(screen.getByTestId(`reschedule-save-${recheck.id}`));
    await waitFor(() => expect(screen.getByTestId("visit-timing-day")).toHaveValue("2026-12-20"));
    await waitFor(() => expect(screen.getByText("Keep the time")).not.toBeDisabled());
    api.post.mockResolvedValueOnce({ data: newer });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-21" } });
    fireEvent.click(screen.getByTestId(`reschedule-save-${recheck.id}`));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1]).toEqual({ timing: { mode: "day", day: "2026-12-21" }, reason: null, expected_revision: 9 });
  });

  test("a form for moving a visit goes when the horse does", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(404, "Horse not found"));
    show();
    fireEvent.click(await screen.findByTestId(`visit-reschedule-${recheck.id}`));
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-15" } });
    serve({ [CENTER]: { ...routes.center, shared_horses: [] } });
    fireEvent.click(screen.getByTestId(`reschedule-save-${recheck.id}`));
    await waitFor(() => expect(screen.queryByTestId(`reschedule-form-${recheck.id}`)).toBeNull());
    expect(screen.getByTestId(`visit-cancel-${recheck.id}`)).toBeInTheDocument();
  });

  test("the same time can't be saved, so an untouched form never moves a visit", async () => {
    serve();
    show();
    fireEvent.click(await screen.findByTestId(`visit-reschedule-${recheck.id}`));
    const save = screen.getByTestId(`reschedule-save-${recheck.id}`);
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-15" } });
    expect(save).not.toBeDisabled();
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: recheck.timing.day } });
    expect(save).toBeDisabled();
  });

  test("a form closed when access went doesn't come back with it", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(404, "Horse not found"));
    show();
    fireEvent.click(await screen.findByTestId(`visit-reschedule-${recheck.id}`));
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-15" } });
    serve({ [CENTER]: { ...routes.center, shared_horses: [] } });
    fireEvent.click(screen.getByTestId(`reschedule-save-${recheck.id}`));
    await waitFor(() => expect(screen.queryByTestId(`reschedule-form-${recheck.id}`)).toBeNull());
    serve();   // a reload brings the horse back
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    fireEvent.click(await screen.findByTestId(`visit-cancel-${moved.id}`));
    fireEvent.click(screen.getByTestId(`cancel-save-${moved.id}`));
    expect(await screen.findByTestId(`visit-reschedule-${recheck.id}`)).toBeInTheDocument();
    expect(screen.queryByTestId(`reschedule-form-${recheck.id}`)).toBeNull();
  });

  test("a refusal goes when its form does", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(422, "Check that visit."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    await screen.findByTestId("provider-visits-notice");
    await waitFor(() => expect(screen.getByText("Keep the visit")).not.toBeDisabled());
    fireEvent.click(screen.getByText("Keep the visit"));
    expect(screen.queryByTestId("provider-visits-notice")).toBeNull();
  });

  test("a refusal still shows when the reload took its row away", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(404, "Not found"));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    serve({ [VISITS]: refused(404, "Not found") });
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("Not found");
    expect(screen.queryByTestId("provider-visits")).toBeNull();
  });

  test("a refusal shows beside what was refused", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    const row = screen.getByTestId(`provider-visit-${recheck.id}`);
    expect(await within(row).findByTestId("provider-visits-notice")).toHaveTextContent("This visit changed");
  });

  test("a visit changed elsewhere says so and shows what is true now", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    const before = api.get.mock.calls.length;
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("This visit changed");
    await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
  });

  test("a visit shows what it moved from and why, and why it was cancelled", async () => {
    serve();
    show();
    await screen.findByTestId("provider-visits");
    const row = screen.getByTestId(`provider-visit-${moved.id}`);
    expect(row).toHaveTextContent(`Was ${timingLabel(moved.timing_history[0].timing)}: Truck in the shop.`);
    expect(screen.getByTestId(`provider-visit-${byState("cancelled").id}`)).toHaveTextContent("Your reason: Client moved barns.");
    expect(screen.getByTestId(`provider-visit-${recheck.id}`)).not.toHaveTextContent("Was ");
  });

  test("while one visit is saving, nothing else can start", async () => {
    serve();
    api.post.mockReturnValueOnce(new Promise(() => {}));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    expect(screen.getByTestId(`visit-cancel-${moved.id}`)).toBeDisabled();
    expect(screen.getByTestId(`visit-reschedule-${moved.id}`)).toBeDisabled();
    expect(screen.getByTestId(`visit-request-accept-${spring.id}`)).toBeDisabled();
  });
});

describe("recording a result", () => {
  const recheck = routes.visits.items.find((row) => row.service === "Recheck");
  const seen = routes.visits.items.find((row) => row.service === "Two horses, one seen");
  const done = routes.visits.items.find((row) => row.service === "All done");
  const bella = routes.center.shared_horses.find((horse) => horse.name === "Bella").id;
  const openFor = async (visit, horse) => { fireEvent.click(await screen.findByTestId(`visit-result-open-${visit.id}-${horse}`)); return screen.getByTestId("result-save"); };

  test("each horse shows where it stands, and a horse no longer shared is never named", async () => {
    serve();
    show();
    await screen.findByTestId("provider-visits");
    expect(screen.getByTestId(`visit-result-${recheck.id}-${bella}`)).toHaveTextContent("Bella: No result yet");
    expect(screen.getByTestId(`visit-result-${seen.id}-${bella}`)).toHaveTextContent("Bella: Partly done");
    expect(screen.getByTestId(`visit-result-${seen.id}-${bella}`)).toHaveTextContent("Still to do: Second hoof.");
    const gone = seen.horse_ids.find((id) => id !== bella);
    expect(screen.getByTestId(`visit-result-${seen.id}-${gone}`)).toHaveTextContent("A horse no longer shared with you: No result yet");
    expect(screen.queryByTestId(`visit-result-open-${seen.id}-${gone}`)).toBeNull();
  });

  test("a corrected result says so and shows what was recorded", async () => {
    serve();
    show();
    const row = await screen.findByTestId(`visit-result-${done.id}-${bella}`);
    expect(row).toHaveTextContent("Bella: Completed (corrected)");
    expect(row).toHaveTextContent("Full exam");
    expect(row).toHaveTextContent("Sound at the trot.");
    expect(row).toHaveTextContent(/Done [A-Z][a-z]{2} \d+, \d{4}/);
    expect(row).toHaveTextContent(/Follow up by [A-Z][a-z]{2} \d+, \d{4}/);
  });

  test("a cancelled visit has no results to record", async () => {
    serve();
    show();
    await screen.findByTestId("provider-visits");
    const cancelled = byState("cancelled");
    expect(screen.queryByTestId(`visit-result-${cancelled.id}-${cancelled.horse_ids[0]}`)).toBeNull();
  });

  test("an unresolved outcome must say what still needs doing", async () => {
    serve();
    show();
    const save = await openFor(recheck, bella);
    expect(save).not.toBeDisabled();
    fireEvent.change(screen.getByTestId("result-outcome"), { target: { value: "not_seen" } });
    expect(save).toBeDisabled();
    expect(screen.getByLabelText("What still needs doing")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("result-remaining"), { target: { value: "   " } });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("result-remaining"), { target: { value: "Come back Tuesday." } });
    expect(save).not.toBeDisabled();
  });

  test("sends what the route takes, trimmed, with empty fields as nothing", async () => {
    serve({ [VISITS]: { items: [{ ...recheck, revision: 4 }] } });
    api.post.mockResolvedValueOnce({ data: recheck });
    show();
    const save = await openFor(recheck, bella);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "  Sound. " } });
    fireEvent.change(screen.getByTestId("result-follow-up"), { target: { value: "2026-12-01" } });
    fireEvent.click(save);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Result saved."));
    const [url, body, config] = api.post.mock.calls[0];
    expect(url).toBe(`${VISITS}/${recheck.id}/results`);
    expect(config).toBe(mockConfig);
    expect(body).toEqual({ horse_id: bella, outcome: "completed", performed_on: null, follow_up_due: "2026-12-01", service_performed: null, notes: "Sound.", remaining_work: null, corrects_version: null, expected_revision: 4, operation_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/) });
    await waitFor(() => expect(screen.queryByTestId(`result-form-${recheck.id}-${bella}`)).toBeNull());
  });

  test("a correction starts from the result, names its version, and needs a change", async () => {
    const latest = done.results[0];
    serve();
    api.post.mockResolvedValueOnce({ data: done });
    show();
    const save = await openFor(done, bella);
    expect(screen.getByTestId("result-notes")).toHaveValue(latest.notes);
    expect(screen.getByTestId("result-service")).toHaveValue(latest.service_performed);
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "Better wording." } });
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toMatchObject({ corrects_version: latest.version, notes: "Better wording.", service_performed: latest.service_performed, performed_on: latest.performed_on });
  });

  test("a retry of the same result reuses its id; a changed result gets a new one", async () => {
    serve();
    api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error"));
    show();
    await openFor(recheck, bella);
    const send = async (times) => { fireEvent.click(screen.getByTestId("result-save")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(times)); await waitFor(() => expect(screen.getByTestId("result-save")).not.toBeDisabled()); };
    await send(1);
    await send(2);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "Different." } });
    await send(3);
    const ids = api.post.mock.calls.map(([, body]) => body.operation_id);
    expect(ids[0]).toBe(ids[1]);
    expect(ids[2]).not.toBe(ids[0]);
  });

  test("a mistyped date is stopped", async () => {
    serve();
    show();
    const save = await openFor(recheck, bella);
    fireEvent.change(screen.getByTestId("result-follow-up"), { target: { value: "20266-12-01" } });
    expect(screen.getByText("Check the date.")).toBeInTheDocument();
    expect(save).toBeDisabled();
  });

  test("the form says who reads it and what saving does", async () => {
    serve();
    show();
    await openFor(recheck, bella);
    const notes = screen.getByTestId("result-who-reads");
    expect(notes).toHaveTextContent("Barn staff can see the outcome and dates, but not those words unless the owner shares them.");
    expect(notes).toHaveTextContent("Once a result is saved, this visit's time can't be changed and it can't be cancelled.");
    expect(notes).toHaveTextContent("A completed result can go into the horse's care history");
    expect(notes).not.toHaveTextContent("earlier result");
    fireEvent.change(screen.getByTestId("result-outcome"), { target: { value: "deferred" } });
    expect(notes).not.toHaveTextContent("care history");
  });

  test("a correction says the earlier result stays, and what leaving Completed does", async () => {
    serve();
    show();
    await openFor(done, bella);
    const notes = screen.getByTestId("result-who-reads");
    expect(notes).toHaveTextContent("The earlier result is kept, and the owner can still read it.");
    expect(notes).not.toHaveTextContent("Once a result is saved");
    expect(notes).not.toHaveTextContent("take it out");
    fireEvent.change(screen.getByTestId("result-outcome"), { target: { value: "partial" } });
    expect(notes).toHaveTextContent("Changing this from Completed can take it out of the horse's care history.");
  });

  test("a stray space is not a correction", async () => {
    serve();
    show();
    const save = await openFor(done, bella);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: `${done.results[0].notes} ` } });
    expect(save).toBeDisabled();
  });

  test("when the center can't say, no horse is called lost, and the server decides", async () => {
    serve({ [CENTER]: refused(500) });
    show();
    const row = await screen.findByTestId(`visit-result-${recheck.id}-${bella}`);
    expect(row).toHaveTextContent("A horse: No result yet");
    expect(row).not.toHaveTextContent("no longer shared");
    expect(screen.getByTestId(`visit-result-open-${recheck.id}-${bella}`)).toBeInTheDocument();
  });

  test("without names, a visit with several horses offers no way to record on the wrong one", async () => {
    const two = { ...recheck, horse_ids: routes.center.shared_horses.map((horse) => horse.id) };
    serve({ [CENTER]: refused(500), [VISITS]: { items: [two] } });
    show();
    expect(await screen.findByTestId(`visit-unnamed-${two.id}`)).toHaveTextContent("Horse names couldn't be loaded");
    for (const id of two.horse_ids) expect(screen.queryByTestId(`visit-result-open-${two.id}-${id}`)).toBeNull();
  });

  test("a later load that can't say forgets what it knew about who is lost", async () => {
    const moved = routes.visits.items.find((row) => row.service === "Moved visit");
    const gained = { ...recheck, horse_ids: ["granted-since"] };
    serve({ [VISITS]: { items: [recheck, moved] } });
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${moved.id}`));
    serve({ [CENTER]: refused(500), [VISITS]: { items: [gained, moved] } });
    fireEvent.click(screen.getByTestId(`cancel-save-${moved.id}`));
    const row = await screen.findByTestId(`visit-result-${recheck.id}-granted-since`);
    expect(row).toHaveTextContent("A horse: No result yet");
    expect(screen.getByTestId(`visit-result-open-${recheck.id}-granted-since`)).toBeInTheDocument();
  });

  test("a cancel refused because a result arrived leaves the results usable", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(409, "Only a planned visit with no recorded results can be cancelled."));
    show();
    fireEvent.click(await screen.findByTestId(`visit-cancel-${recheck.id}`));
    const result = { horse_id: bella, version: 1, outcome: "completed" };
    serve({ [VISITS]: { items: [{ ...recheck, revision: recheck.revision + 1, state: "completed", results: [result] }] } });
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    expect(await screen.findByTestId(`visit-result-open-${recheck.id}-${bella}`)).toHaveTextContent("Correct");
    expect(screen.queryByTestId(`cancel-form-${recheck.id}`)).toBeNull();
  });

  test("another horse's result moving the visit keeps what was typed", async () => {
    const two = { ...recheck, horse_ids: routes.center.shared_horses.map((horse) => horse.id), revision: 1 };
    const other = two.horse_ids.find((id) => id !== bella);
    serve({ [VISITS]: { items: [two] } });
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    await openFor(two, bella);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "A long note." } });
    serve({ [VISITS]: { items: [{ ...two, revision: 2, results: [{ horse_id: other, version: 1, outcome: "completed" }] }] } });
    fireEvent.click(screen.getByTestId("result-save"));
    await screen.findByTestId("provider-visits-notice");
    await waitFor(() => expect(screen.getByTestId("result-save")).not.toBeDisabled());
    expect(screen.getByTestId("result-notes")).toHaveValue("A long note.");
    api.post.mockResolvedValueOnce({ data: two });
    fireEvent.click(screen.getByTestId("result-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1]).toMatchObject({ notes: "A long note.", expected_revision: 2 });
  });

  test("this horse's own result changing starts the form again", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    await openFor(recheck, bella);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "Out of date." } });
    const result = { horse_id: bella, version: 1, outcome: "completed", notes: "Recorded elsewhere." };
    serve({ [VISITS]: { items: [{ ...recheck, revision: recheck.revision + 1, results: [result] }] } });
    fireEvent.click(screen.getByTestId("result-save"));
    await waitFor(() => expect(screen.getByTestId("result-notes")).toHaveValue("Recorded elsewhere."));
  });

  test("one form at a time on a visit", async () => {
    const two = { ...recheck, horse_ids: routes.center.shared_horses.map((horse) => horse.id) };
    serve({ [VISITS]: { items: [two] } });
    show();
    await openFor(two, bella);
    const other = two.horse_ids.find((id) => id !== bella);
    expect(screen.queryByTestId(`visit-result-open-${two.id}-${other}`)).toBeNull();
    expect(screen.queryByTestId(`visit-reschedule-${two.id}`)).toBeNull();
  });

  test("a form goes for good when the horse does", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(404, "Horse not found")).mockRejectedValueOnce(refused(409, "This visit changed since you loaded it. Reload and try again."));
    show();
    const save = await openFor(recheck, bella);
    serve({ [CENTER]: { ...routes.center, shared_horses: [] } });
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByTestId(`result-form-${recheck.id}-${bella}`)).toBeNull());
    expect(await screen.findByTestId("provider-visits-notice")).toHaveTextContent("Horse not found");
    serve();
    fireEvent.click(screen.getByTestId(`visit-cancel-${recheck.id}`));
    fireEvent.click(screen.getByTestId(`cancel-save-${recheck.id}`));
    await screen.findByText(/This visit changed/);
    await waitFor(() => expect(screen.getByText("Keep the visit")).not.toBeDisabled());
    fireEvent.click(screen.getByText("Keep the visit"));
    expect(await screen.findByTestId(`visit-result-open-${recheck.id}-${bella}`)).toBeInTheDocument();
    expect(screen.queryByTestId(`result-form-${recheck.id}-${bella}`)).toBeNull();
  });

  test("a refusal shows beside the visit and keeps what was typed", async () => {
    serve();
    api.post.mockRejectedValueOnce(refused(422, "Say what remains to be done for a horse that was not fully seen."));
    show();
    await openFor(recheck, bella);
    fireEvent.change(screen.getByTestId("result-notes"), { target: { value: "Typed." } });
    fireEvent.click(screen.getByTestId("result-save"));
    const row = screen.getByTestId(`provider-visit-${recheck.id}`);
    expect(await within(row).findByTestId("provider-visits-notice")).toHaveTextContent("Say what remains");
    expect(screen.getByTestId("result-notes")).toHaveValue("Typed.");
  });
});


// Lead ruling, 9 Nov 2026: a visit is in person or virtual (visit_modes on). The server says so on the visits list.
describe("in person or virtual", () => {
  const fill = () => {
    fireEvent.click(screen.getByLabelText("Bella"));
    fireEvent.change(screen.getByTestId("plan-visit-service"), { target: { value: "Check-in" } });
    fireEvent.change(screen.getByTestId("visit-timing-day"), { target: { value: "2026-12-01" } });
  };

  test("with the switch on the provider says where, and a virtual visit says so", async () => {
    const virtual = { ...routes.visits.items[0], visit_mode: "virtual" };
    serve({ [VISITS]: { ...routes.visits, items: [virtual], visit_modes: true } });
    api.post.mockResolvedValueOnce({ data: virtual });
    show();
    expect(await screen.findByTestId(`provider-visit-${virtual.id}`)).toHaveTextContent("Virtual");
    fireEvent.click(screen.getByTestId("plan-visit-open"));
    fill();
    fireEvent.change(screen.getByTestId("plan-visit-mode"), { target: { value: "virtual" } });
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    expect(api.post.mock.calls[0][1].visit_mode).toBe("virtual");
  });

  test("with the switch off there is no choice and nothing extra is sent", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: routes.visits.items[0] });
    show();
    fireEvent.click(await screen.findByTestId("plan-visit-open"));
    expect(screen.queryByTestId("plan-visit-mode")).toBeNull();
    fill();
    fireEvent.click(screen.getByTestId("plan-visit-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    expect(api.post.mock.calls[0][1]).not.toHaveProperty("visit_mode");
  });
});

// #1618: where the Provider plan is the reason planning is locked, the card links to My Membership, where it is chosen.
// A capability not yet available is opened by no plan, so it gets no link.
describe("the way to the Provider plan", () => {
  test("the free plan's locked card links to My Membership", async () => {
    serve({ [CENTER]: freeCenter });
    show();
    const card = await screen.findByTestId("provider-visits-locked");
    expect(await within(card).findByTestId("provider-visits-plan-link")).toHaveAttribute("href", "/billing/subscription");
    expect(within(card).getByTestId("provider-visits-plan-link").textContent).toBe("Choose the Provider plan on My Membership");
  });

  test("a capability not yet available gets no link", async () => {
    serve({ [CENTER]: { ...routes.center, entitlements: { capabilities: { client_notes: "disabled_pending_verification" } } } });
    show();
    await screen.findByTestId("provider-visits-locked");
    expect(screen.queryByTestId("provider-visits-plan-link")).toBeNull();
  });

  test.each([
    ["for want of the plan", "locked", true],
    ["for a capability not yet available", "disabled_pending_verification", false],
  ])("with the center unread, a refusal %s links to My Membership only when the plan is the reason", async (_name, state, linked) => {
    serve({ [CENTER]: refused(500, "boom"), [VISITS]: refused(403, { ...routes.premium_refusal.detail, state }) });
    show();
    await screen.findByTestId("provider-visits-locked");
    if (linked) await screen.findByTestId("provider-visits-plan-link");
    await settle();
    expect(Boolean(screen.queryByTestId("provider-visits-plan-link"))).toBe(linked);
  });

  test.each([
    ["closed", { checkout_open: false }],
    ["not said", {}],
    ["unread", refused(500, "boom")],
  ])("while the web Checkout would refuse (%s), the free plan's locked card offers no link", async (_name, me) => {
    serve({ [CENTER]: freeCenter, "/subscriptions/me": me });
    show();
    await screen.findByTestId("provider-visits-locked");
    await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/subscriptions/me")).toBe(true));
    await settle();
    expect(screen.queryByTestId("provider-visits-plan-link")).toBeNull();
  });
});

// FF-10-R010 (G-064): the results answer says when the result was saved but its care-history entry wasn't written
// (care_ledger, core/provider_service_closure.ledger_outcome): "failed" where sending the same result again can write
// it, "refused" where it can't. The row says so; Try Again sends the identical request, the same operation id.
describe("a result saved without its care history entry", () => {
  const recheck = routes.visits.items.find((row) => row.service === "Recheck");
  const bella = routes.center.shared_horses.find((horse) => horse.name === "Bella").id;
  const NOT_YET = "Result saved. It isn't in the horse's care history yet.";
  const REFUSED = "Result saved. It couldn't be added to the horse's care history.";
  const save = async () => {
    fireEvent.click(await screen.findByTestId(`visit-result-open-${recheck.id}-${bella}`));
    fireEvent.click(screen.getByTestId("result-save"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Result saved."));
  };

  test("a failed write says so, and Try Again sends the identical request once, then the notice goes", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: { ...recheck, care_ledger: "failed" } });
    show();
    await save();
    const notice = await screen.findByTestId(`visit-ledger-${recheck.id}-${bella}`);
    expect(notice).toHaveTextContent(NOT_YET);
    let release;
    api.post.mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    const again = within(notice).getByRole("button", { name: "Try Again" });
    fireEvent.click(again);
    fireEvent.click(again);   // a double click sends once
    expect(api.post).toHaveBeenCalledTimes(2);
    const [[url, first, config], [url2, second, config2]] = api.post.mock.calls;
    expect([url2, config2]).toEqual([url, config]);
    expect(second).toEqual(first);   // the same body, operation id and revision included
    expect(second.operation_id).toEqual(expect.any(String));
    await act(async () => { release({ data: recheck }); });
    await waitFor(() => expect(screen.queryByTestId(`visit-ledger-${recheck.id}-${bella}`)).toBeNull());
  });

  test("a resend that fails again keeps the notice and its button", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: { ...recheck, care_ledger: "failed" } })
      .mockResolvedValueOnce({ data: { ...recheck, care_ledger: "failed" } });
    show();
    await save();
    fireEvent.click(within(await screen.findByTestId(`visit-ledger-${recheck.id}-${bella}`)).getByRole("button", { name: "Try Again" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    await act(settle);
    const notice = screen.getByTestId(`visit-ledger-${recheck.id}-${bella}`);
    expect(notice).toHaveTextContent(NOT_YET);
    expect(within(notice).getByRole("button", { name: "Try Again" })).toBeEnabled();
  });

  test("a refused write says so, with no button, since sending it again can't help", async () => {
    serve();
    api.post.mockResolvedValueOnce({ data: { ...recheck, care_ledger: "refused" } });
    show();
    await save();
    const notice = await screen.findByTestId(`visit-ledger-${recheck.id}-${bella}`);
    expect(notice).toHaveTextContent(REFUSED);
    expect(within(notice).queryByRole("button")).toBeNull();
  });

  test("an answer with nothing wrong, or a word the page doesn't know, shows no notice", async () => {
    for (const answer of [recheck, { ...recheck, care_ledger: "recorded" }, { ...recheck, care_ledger: null }]) {
      serve();
      api.post.mockResolvedValueOnce({ data: answer });
      const { unmount } = show();
      await save();
      await act(settle);
      expect(screen.queryByTestId(`visit-ledger-${recheck.id}-${bella}`)).toBeNull();
      unmount(); jest.clearAllMocks();
    }
  });
});
