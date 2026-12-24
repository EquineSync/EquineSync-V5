// FF-46-R002: the service requests a provider has received, against the shapes GET /service-provider/service-requests
// and POST .../decision return (core.provider_service_menu.provider_view: no barn_id and none of _NEVER_SHOWN).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderServiceRequestsCard from "./ProviderServiceRequestsCard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
}));

const ROUTE = "/service-provider/service-requests";
// core.provider_service_menu._snapshot: the service as it was offered when the request was sent.
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
// A request as request_service writes it, seen by the provider.
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: "h1", horse_name: "Bella", requester_user_id: "o1", requester_name: "Olive Owner", details: "Front left is tender.",
  status: "submitted", decision: null, revision: 1, created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00",
  ...over,
});
const custom = request({ id: "psr_2", service_id: null, service: null, custom_title: "Pre-purchase help", details: "A second opinion on a sale horse." });
const decided = (status, note) => ({ status, decision: { by: "p1", at: "2026-12-06T09:00:00+00:00", note }, revision: 2 });
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const serve = (items) => api.get.mockResolvedValue({ data: { items } });

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; serve([]); });

test("stays away while the switch is off or the reader is not a provider, and after a failed first load", async () => {
  for (const failure of [refused(404, "Not found"), refused(403, "Service provider account required"), refused(500), new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = render(<ProviderServiceRequestsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROUTE, mockConfig));
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("an answer for someone who has since changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { container } = render(<ProviderServiceRequestsCard />);
  mockCurrent = false;
  // Inside act, so that anything the answer draws is on screen before the check.
  await act(async () => { answer({ data: { items: [request()] } }); await settle(); });
  expect(container).toBeEmptyDOMElement();
});

test("says when nothing has come in", async () => {
  render(<ProviderServiceRequestsCard />);
  expect(await screen.findByTestId("provider-service-requests-empty")).toHaveTextContent("No service requests have come in yet.");
});

test("shows waiting requests first, in words, with the service as it was offered", async () => {
  serve([
    request({ id: "psr_3", ...decided("declined", "Booked out until January."), created_at: "2026-12-07T09:00:00+00:00" }),
    request(),
    custom,
    request({ id: "psr_4", status: "withdrawn", revision: 2 }),
  ]);
  render(<ProviderServiceRequestsCard />);
  const rows = await screen.findAllByTestId(/^provider-service-request-psr_\d$/);
  expect(rows.map((row) => row.dataset.testid)).toEqual(["provider-service-request-psr_1", "provider-service-request-psr_2",
    "provider-service-request-psr_3", "provider-service-request-psr_4"]);
  const waiting = rows[0];
  expect(waiting).toHaveTextContent("Waiting for your answer");
  expect(waiting).toHaveTextContent("Bella · from Olive Owner · sent date:2026-12-05T09:00:00+00:00");
  expect(waiting).toHaveTextContent("As offered: Barn visit · $85 fixed price · terms version 2");
  expect(waiting).toHaveTextContent("Front left is tender.");
  expect(rows[1]).toHaveTextContent("Pre-purchase help (custom request)");
  expect(rows[2]).toHaveTextContent("Declined");
  expect(rows[2]).toHaveTextContent("Your note: Booked out until January.");
  expect(within(rows[2]).queryByTestId("provider-service-request-accept-psr_3")).toBeNull();
  expect(rows[3]).toHaveTextContent("No longer open");
  expect(within(rows[3]).queryByTestId("provider-service-request-answer-psr_4")).toBeNull();
  expect(screen.getByTestId("provider-service-requests")).toHaveTextContent("Requests from horse owners, or a minor owner's guardian, for a service on your menu, or a custom request.");
  expect(screen.getByTestId("provider-service-requests")).toHaveTextContent("Accepting doesn't book a visit or charge anything.");
});

test("accepting sends once for a double click, with the note left out when there is none", async () => {
  serve([request()]);
  api.post.mockResolvedValue({ data: request(decided("accepted", null)) });
  render(<ProviderServiceRequestsCard />);
  const accept = await screen.findByTestId("provider-service-request-accept-psr_1");
  serve([request(decided("accepted", null))]);
  act(() => { fireEvent.click(accept); expect(accept).toBeEnabled(); fireEvent.click(accept); });
  await waitFor(() => expect(screen.getByTestId("provider-service-request-psr_1")).toHaveTextContent("Accepted"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${ROUTE}/psr_1/decision`, { decision: "accept", note: null }, mockConfig);
  expect(toast.success).toHaveBeenCalledWith("Accepted. The client sees your answer.");
});

test("declining needs a reason, and sends it", async () => {
  serve([request()]);
  api.post.mockResolvedValue({ data: request(decided("declined", "Booked out until January.")) });
  render(<ProviderServiceRequestsCard />);
  const decline = await screen.findByTestId("provider-service-request-decline-psr_1");
  expect(decline).toBeDisabled();
  fireEvent.change(screen.getByTestId("provider-service-request-note-psr_1"), { target: { value: "  Booked out until January. " } });
  expect(decline).toBeEnabled();
  fireEvent.click(decline);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${ROUTE}/psr_1/decision`, { decision: "decline", note: "Booked out until January." }, mockConfig));
});

test("a request decided or withdrawn meanwhile shows the server's words and what is true now", async () => {
  serve([request()]);
  api.post.mockRejectedValue(refused(409, "This request has already been decided or withdrawn."));
  render(<ProviderServiceRequestsCard />);
  const accept = await screen.findByTestId("provider-service-request-accept-psr_1");
  serve([request({ status: "withdrawn", revision: 2 })]);
  fireEvent.click(accept);
  expect(await screen.findByTestId("provider-service-request-notice-psr_1")).toHaveTextContent("This request has already been decided or withdrawn.");
  await waitFor(() => expect(screen.getByTestId("provider-service-request-psr_1")).toHaveTextContent("No longer open"));
  expect(screen.queryByTestId("provider-service-request-answer-psr_1")).toBeNull();
});

test("a request from someone whose account was deleted reads whole: no title, no details and no name of theirs", async () => {
  // What core.provider_service_menu.forget_person leaves of a custom request that was waiting, and of an answered one.
  const cleared = { custom_title: null, details: null, requester_name: "Deleted User" };
  serve([{ ...custom, ...cleared, status: "withdrawn", revision: 2 }, request({ ...cleared, id: "psr_5", ...decided("accepted", "See you then.") })]);
  render(<ProviderServiceRequestsCard />);
  const waited = await screen.findByTestId("provider-service-request-psr_2");
  expect(waited).toHaveTextContent("Service request (custom request)");
  expect(waited).toHaveTextContent("Bella · from Deleted User · sent date:2026-12-05T09:00:00+00:00");
  expect(waited).toHaveTextContent("No longer open");
  expect(screen.queryByTestId("provider-service-request-answer-psr_2")).toBeNull();
  const answered = screen.getByTestId("provider-service-request-psr_5");
  expect(answered).toHaveTextContent("Routine trim");
  expect(answered).toHaveTextContent("Your note: See you then.");
  for (const row of [waited, answered]) expect(row).not.toHaveTextContent(/undefined|null/);
});

test("an unclear answer is never sent again on its own: the list reloads and the provider is asked to check", async () => {
  serve([request()]);
  api.post.mockRejectedValue(refused(503));
  render(<ProviderServiceRequestsCard />);
  fireEvent.click(await screen.findByTestId("provider-service-request-accept-psr_1"));
  expect(await screen.findByTestId("provider-service-request-notice-psr_1")).toHaveTextContent("We couldn't confirm your answer was saved. Check this request below before answering again.");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("a decision answered after the person changed is not applied", async () => {
  serve([request()]);
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  render(<ProviderServiceRequestsCard />);
  fireEvent.click(await screen.findByTestId("provider-service-request-accept-psr_1"));
  mockCurrent = false;
  await act(async () => { answer({ data: request(decided("accepted", null)) }); await settle(); });
  expect(toast.success).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledTimes(1);
});

// G-068: the provider is told who asked only while a grant they hold on the horse shows them who owns it, and did when
// the request was sent (provider_service_menu.for_provider); otherwise requester_name is null, whatever the reason, and
// one neutral phrase stands in, so the card never says why the name is held back.
test("a request whose sender the provider isn't told reads from a client, and never names anyone", async () => {
  serve([request({ requester_name: null })]);
  render(<ProviderServiceRequestsCard />);
  const row = await screen.findByTestId("provider-service-request-psr_1");
  expect(row).toHaveTextContent("Bella · from a client · sent date:2026-12-05T09:00:00+00:00");
  expect(row).not.toHaveTextContent(/guardian|Olive|null|undefined/);
});
