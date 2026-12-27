// FF-46-R002: the owner side's service requests, when the list of requests cannot be read again after it was read
// once. What shows is the last list read, marked as possibly out of date, until a read succeeds. Shapes as the server
// returns them: GET /me/provider-service-requests and the withdraw route's answer (_request_view: the whole request
// without operation_id); a server failure as the app's server sends it (status 500, a plain-text body).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import OwnerProviderServices from "./OwnerProviderServices";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const HORSE = "h1";
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = "/me/provider-service-requests/eligibility";
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: HORSE, horse_name: "Bella", barn_id: "b1", requester_user_id: "o1", requester_name: "Olive Owner",
  details: "Front left is tender.", status: "submitted", decision: null, revision: 1,
  created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00", ...over,
});
const WITHDRAWN = request({ status: "withdrawn", revision: 2, updated_at: "2026-12-06T09:00:00+00:00" });
const serverFailed = () => Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: "Internal Server Error" } });
let mine;   // the list's next answer: rows, or an Error
const listReads = () => api.get.mock.calls.filter(([url]) => url === MINE).length;

beforeEach(() => {
  jest.clearAllMocks();
  mine = [request()];
  api.get.mockImplementation((url) => {
    if (url === MINE) return mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    return Promise.reject(Object.assign(new Error("Request failed with status code 404"), { response: { status: 404, data: { detail: "Not found" } } }));
  });
});

test("a list that cannot be read again keeps the last list, marked as possibly out of date, until Try again reads it", async () => {
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  const row = await screen.findByTestId("owner-provider-request-psr_1");
  expect(row).toHaveTextContent("Waiting for the provider");
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();

  // The withdrawal is saved; the list read that follows it fails.
  api.post.mockResolvedValueOnce({ data: WITHDRAWN });
  mine = serverFailed();
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  const stale = await screen.findByTestId("owner-provider-requests-stale");
  expect(stale).toHaveTextContent("This may be out of date. Try again");
  expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("Waiting for the provider");   // the last list read
  expect(listReads()).toBe(2);

  // Try again reads the list; while that fails too, the line stays.
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(listReads()).toBe(3));
  expect(screen.getByTestId("owner-provider-requests-stale")).toBeInTheDocument();

  // A read that succeeds shows what is true now and removes the line.
  mine = [WITHDRAWN];
  fireEvent.click(within(screen.getByTestId("owner-provider-requests-stale")).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open"));
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-request-withdraw-psr_1")).not.toBeInTheDocument();
  expect(listReads()).toBe(4);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("with no request for this horse, a list that cannot be read again still says so", async () => {
  mine = [];
  render(<OwnerProviderServices horseId={HORSE} providers={[{ id: "p1", name: "Dr Avery" }]} />);
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-requests")).not.toBeInTheDocument();
  // An unclear send reads the list again; that read fails.
  api.get.mockImplementation((url) => {
    if (url === MINE) return mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    if (url === "/provider-menus/p1") return Promise.resolve({ data: { provider: { id: "p1", name: "Dr Avery Vet" }, services: [],
      custom_request: { available: true, note: "Describe what you need; the provider reviews it like any request." } } });
    return Promise.reject(serverFailed());
  });
  fireEvent.click(screen.getByTestId("owner-provider-services-open-p1"));
  fireEvent.click(await screen.findByTestId("owner-provider-custom-open"));
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Pre-purchase help" } });
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "Vetting on Friday." } });
  api.post.mockRejectedValueOnce(serverFailed());
  mine = serverFailed();
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-requests-stale")).toHaveTextContent("This may be out of date. Try again");
  expect(screen.getByTestId("owner-provider-request-notice")).toHaveTextContent("We couldn't confirm your request was sent.");
  expect(api.post).toHaveBeenCalledTimes(1);
});

// "Try again" reads the list without waiting for anything else, so its read can be out while a withdrawal or a send
// is saved and reads the list itself. The earlier read may have been served before that write: only the latest
// read's answer is shown.
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
// Nothing reached the server: the withdrawal got no answer, and neither did the list read after it.
const offline = () => new Error("Network Error");
async function staleWhileWaiting() {
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Waiting for the provider");
  api.post.mockRejectedValueOnce(offline());
  mine = offline();
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  const stale = await screen.findByTestId("owner-provider-requests-stale");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-withdraw-psr_1")).toBeEnabled());
  return stale;
}
// Try again's read is out; then the withdrawal is saved and its own list read answers with the request withdrawn.
async function withdrawnWhileTryAgainIsOut(stale) {
  const early = held();
  const before = listReads();
  mine = null;
  api.get.mockImplementation((url) => {
    if (url === MINE) return mine === null ? early.promise : Promise.resolve({ data: { items: mine } });
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    return Promise.reject(serverFailed());
  });
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(listReads()).toBe(before + 1));
  api.post.mockResolvedValueOnce({ data: WITHDRAWN });
  mine = [WITHDRAWN];
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open"));
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(listReads()).toBe(before + 2);
  return early;
}

test("Try again's read, answered after a withdrawal's own list read, does not put the request back as waiting", async () => {
  const early = await withdrawnWhileTryAgainIsOut(await staleWhileWaiting());
  await act(async () => { early.resolve({ data: { items: [request()] } }); await settle(); });   // the list as it was before the withdrawal
  expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open");
  expect(screen.getByTestId("owner-provider-request-psr_1")).not.toHaveTextContent("Waiting for the provider");
  expect(screen.queryByTestId("owner-provider-request-withdraw-psr_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("Try again's read, failing after a withdrawal's own list read, does not mark the fresh list as out of date", async () => {
  const early = await withdrawnWhileTryAgainIsOut(await staleWhileWaiting());
  await act(async () => { early.reject(serverFailed()); await settle(); });
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open");
});

test("a request just sent stays listed when Try again's earlier read answers without it", async () => {
  const MENU = { provider: { id: "p1", name: "Dr Avery Vet" }, services: [],
    custom_request: { available: true, note: "Describe what you need; the provider reviews it like any request." } };
  const SENT = request({ id: "psr_2", service_id: null, service: null, custom_title: "Pre-purchase help", details: "Vetting on Friday." });
  const early = held();
  mine = [];
  api.get.mockImplementation((url) => {
    if (url === MINE) return mine === null ? early.promise : mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    if (url === "/provider-menus/p1") return Promise.resolve({ data: MENU });
    return Promise.reject(serverFailed());
  });
  render(<OwnerProviderServices horseId={HORSE} providers={[{ id: "p1", name: "Dr Avery" }]} />);
  fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1"));
  fireEvent.click(await screen.findByTestId("owner-provider-custom-open"));
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Pre-purchase help" } });
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "Vetting on Friday." } });
  // The first send gets no answer and neither does the list read after it: nothing reached the server.
  api.post.mockRejectedValueOnce(offline());
  mine = offline();
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  const stale = await screen.findByTestId("owner-provider-requests-stale");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-send")).toBeEnabled());
  // Try again's read is out; the same request is sent again, saved, and its own list read brings it.
  const before = listReads();
  mine = null;
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(listReads()).toBe(before + 1));
  api.post.mockResolvedValueOnce({ data: SENT });
  mine = [SENT];
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-psr_2")).toHaveTextContent("Waiting for the provider");
  await act(async () => { early.resolve({ data: { items: [] } }); await settle(); });   // the list as it was before the send
  expect(screen.getByTestId("owner-provider-request-psr_2")).toHaveTextContent("Waiting for the provider");
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
});

// Try again stays on the screen while its read is out, so it can be pressed twice. Between the two reads the request
// was withdrawn somewhere else (the owner's other device): the first read was served before that, the second after.
async function tryAgainTwice(stale) {
  const first = held();
  const before = listReads();
  mine = null;
  api.get.mockImplementation((url) => {
    if (url === MINE) return mine === null ? first.promise : Promise.resolve({ data: { items: mine } });
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    return Promise.reject(serverFailed());
  });
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(listReads()).toBe(before + 1));
  mine = [WITHDRAWN];
  fireEvent.click(within(screen.getByTestId("owner-provider-requests-stale")).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open"));
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(listReads()).toBe(before + 2);
  return first;
}

test("Try again pressed twice: the first read, answered after the second, does not put the older list back", async () => {
  const first = await tryAgainTwice(await staleWhileWaiting());
  await act(async () => { first.resolve({ data: { items: [request()] } }); await settle(); });
  expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open");
  expect(screen.queryByTestId("owner-provider-request-withdraw-psr_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
});

test("Try again pressed twice: the first read, failing after the second, does not bring the out-of-date line back", async () => {
  const first = await tryAgainTwice(await staleWhileWaiting());
  await act(async () => { first.reject(serverFailed()); await settle(); });
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open");
});
