// C72: a trainer's turnout change is a request the owner (or the barn, under the owner's standing care authority)
// approves; owners ask about turnout times only. The panel shows what the server says each person may do.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";
import TurnoutRequestsPanel from "./TurnoutRequestsPanel";

const ALL = [{ field: "turnout_group", label: "Turnout group" }, { field: "stall", label: "Stall" },
  { field: "turnout_schedule", label: "Turnout time" }];
const row = (extra) => ({ id: "tcr_1", horse_id: "h1", horse_name: "Ace", field: "turnout_schedule", field_label: "Turnout time",
  value: "night", base: "day", state: "pending", version: 1, requested_by_name: "Tess", reason: null,
  can_decide: false, can_withdraw: false, ...extra });
const PANEL = { horse_id: "h1", horse_name: "Ace", turnout: { turnout_group: "Geldings", stall: "B4", turnout_schedule: "day" },
  may_ask: [], schedules: ["day", "night"], requests: [], authority: null, can_set_authority: false };
const serve = (panel, on = true) => (url) => Promise.resolve({ data: url.endsWith("/capabilities")
  ? { enabled: on, turnout_requests: on } : { ...PANEL, ...panel } });
const show = () => render(<MemoryRouter><TurnoutRequestsPanel horseId="h1" /></MemoryRouter>);

beforeEach(() => {
  jest.resetAllMocks();
  useAuth.mockReturnValue({ user: { id: "o1", role: "horse_owner" } });
});

test("renders nothing with the switches off, or for someone with no part in the horse's turnout", async () => {
  api.get.mockImplementation(serve({}, false));
  const { container, unmount } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalledWith("/trainer-authority/horses/h1/turnout");
  unmount();
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { turnout_requests: true } })
    : Promise.reject({ response: { status: 403 } }));
  const second = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/horses/h1/turnout"));
  expect(second.container).toBeEmptyDOMElement();
});

test("a failed read says so and retries, instead of vanishing", async () => {
  let fail = true;
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { turnout_requests: true } })
    : fail ? Promise.reject(new Error("offline")) : Promise.resolve({ data: PANEL }));
  show();
  const alert = await screen.findByTestId("turnout-requests-failed");
  fail = false;
  fireEvent.click(alert.querySelector("button"));
  expect(await screen.findByTestId("turnout-requests-panel")).toBeInTheDocument();
});

test("the inbox link shows only to roles the inbox page admits", async () => {
  api.get.mockImplementation(serve({}));
  const { unmount } = show();
  expect(await screen.findByTestId("turnout-requests-inbox-link")).toBeInTheDocument();
  unmount();
  useAuth.mockReturnValue({ user: { id: "g1", role: "groom" } });
  show();
  await screen.findByTestId("turnout-requests-panel");
  expect(screen.queryByTestId("turnout-requests-inbox-link")).toBeNull();
});

test("an owner asks for a turnout time only, and the choices leave out the current time", async () => {
  api.get.mockImplementation(serve({ may_ask: [ALL[2]], can_set_authority: true,
    authority: { granted: true, by_default: true, version: 0 } }));
  api.post.mockResolvedValue({ data: {} });
  show();
  const start = await screen.findByTestId("turnout-request-new");
  expect(start).toHaveTextContent("Request a turnout time change");
  fireEvent.click(start);
  expect(screen.queryByTestId("turnout-request-field")).toBeNull();                 // no location choice for owners
  const value = screen.getByTestId("turnout-request-value");
  expect([...value.querySelectorAll("option")].map((o) => o.value)).toEqual(["", "night"]);
  fireEvent.change(value, { target: { value: "night" } });
  fireEvent.click(screen.getByTestId("turnout-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/horses/h1/turnout-requests",
    expect.objectContaining({ field: "turnout_schedule", value: "night", request_id: expect.any(String) })));
  await waitFor(() => expect(screen.queryByTestId("turnout-request-form")).toBeNull());
});

test("a failed send keeps the form and its request id, so a retry is the same request", async () => {
  api.get.mockImplementation(serve({ may_ask: ALL }));
  api.post.mockRejectedValueOnce({ response: { data: { detail: { message: "Try again" } } } }).mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("turnout-request-new"));
  fireEvent.change(screen.getByTestId("turnout-request-field"), { target: { value: "stall" } });
  fireEvent.change(screen.getByTestId("turnout-request-value"), { target: { value: "C2" } });
  fireEvent.click(screen.getByTestId("turnout-request-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Try again"));
  expect(screen.getByTestId("turnout-request-form")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("turnout-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((c) => c[1]);
  expect(second).toEqual(first);
  expect(first).toMatchObject({ field: "stall", value: "C2" });
});

test("the owner sets the barn's standing authority; barn management only reads it", async () => {
  api.get.mockImplementation(serve({ can_set_authority: true, authority: { granted: true, by_default: true, version: 0 } }));
  api.put.mockResolvedValue({ data: {} });
  const { unmount } = show();
  const authority = await screen.findByTestId("turnout-authority");
  expect(authority).toHaveTextContent("turnout time without asking first");
  expect(authority).toHaveTextContent("Turnout location is the barn's decision.");
  fireEvent.click(screen.getByTestId("turnout-authority-toggle"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/trainer-authority/horses/h1/facility-care", { granted: false, version: 0 }));
  unmount();
  api.get.mockImplementation(serve({ authority: { granted: false, by_default: false, version: 2 } }));
  show();
  expect(await screen.findByTestId("turnout-authority")).toHaveTextContent("The owner approves each change");
  expect(screen.queryByTestId("turnout-authority-toggle")).toBeNull();
  expect(screen.queryByTestId("turnout-request-new")).toBeNull();
});

test("the decider approves, and the buttons stay off until the list is re-read", async () => {
  let release;
  const reread = new Promise((r) => { release = r; });
  let reads = 0;
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { turnout_requests: true } })
    : (reads++ === 0 ? Promise.resolve({ data: { ...PANEL, requests: [row({ can_decide: true })] } })
      : reread.then(() => ({ data: { ...PANEL, requests: [row({ state: "approved" })] } }))));
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("turnout-request-approve-tcr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/turnout-requests/tcr_1/decide",
    { decision: "approve", version: 1 }));
  expect(screen.getByTestId("turnout-request-approve-tcr_1")).toBeDisabled();
  fireEvent.click(screen.getByTestId("turnout-request-approve-tcr_1"));
  release();
  await waitFor(() => expect(screen.queryByTestId("turnout-request-approve-tcr_1")).toBeNull());
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an edited request after a failed send is a new request", async () => {
  api.get.mockImplementation(serve({ may_ask: ALL }));
  api.post.mockRejectedValueOnce({ response: { data: { detail: "Try again" } } }).mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("turnout-request-new"));
  fireEvent.change(screen.getByTestId("turnout-request-value"), { target: { value: "Mares" } });
  fireEvent.click(screen.getByTestId("turnout-request-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Try again"));
  fireEvent.change(screen.getByTestId("turnout-request-value"), { target: { value: "Geldings 2" } });
  fireEvent.click(screen.getByTestId("turnout-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((c) => c[1]);
  expect(second.request_id).not.toEqual(first.request_id);
});

test("the decider declines with a reason; the requester withdraws", async () => {
  api.get.mockImplementation(serve({ requests: [row({ can_decide: true }), row({ id: "tcr_2", can_withdraw: true })] }));
  api.post.mockResolvedValue({ data: {} });
  show();
  expect(await screen.findByTestId("turnout-request-tcr_1")).toHaveTextContent("Turnout time: Day (out after morning feed)");
  expect(screen.getByTestId("turnout-request-value-tcr_1")).toHaveTextContent("Night");
  expect(screen.queryByTestId("turnout-request-withdraw-tcr_1")).toBeNull();
  expect(screen.queryByTestId("turnout-request-approve-tcr_2")).toBeNull();
  fireEvent.click(screen.getByTestId("turnout-request-decline-tcr_1"));
  expect(screen.getByTestId("turnout-request-decline-send-tcr_1")).toBeDisabled();
  fireEvent.change(screen.getByTestId("turnout-request-reason-tcr_1"), { target: { value: "Night field is full" } });
  fireEvent.click(screen.getByTestId("turnout-request-decline-send-tcr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/turnout-requests/tcr_1/decide",
    { decision: "decline", version: 1, reason: "Night field is full" }));
  fireEvent.click(await screen.findByTestId("turnout-request-withdraw-tcr_2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/turnout-requests/tcr_2/withdraw", { version: 1 }));
});
