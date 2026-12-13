// FF-46-R002: the provider's service requests when two reads of the list answer out of order. "Try again" reads the
// list whenever it is pressed, and a decision reads the list itself once it is saved, so a Try again read can still
// be out when a decision's own read answers. Only the latest read's answer or failure is used.
// Shapes as the server returns them: GET /service-provider/service-requests and POST .../decision
// (core.provider_service_menu.provider_view); a server failure as the app's server sends it (500, a plain-text body).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderServiceRequestsCard from "./ProviderServiceRequestsCard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
}));

const ROUTE = "/service-provider/service-requests";
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: "h1", horse_name: "Bella", requester_user_id: "o1", requester_name: "Olive Owner", details: "Front left is tender.",
  status: "submitted", decision: null, revision: 1, created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00",
  ...over,
});
const ACCEPTED = { status: "accepted", decision: { by: "p1", at: "2026-12-06T09:00:00+00:00", note: null }, revision: 2,
  updated_at: "2026-12-06T09:00:00+00:00" };
const FIRST = request();
const SECOND = request({ id: "psr_2", service_id: null, service: null, custom_title: "Pre-purchase help", details: "A second opinion on a sale horse." });
const list = (...items) => ({ data: { items } });
const serverFailed = () => Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: "Internal Server Error" } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const listReads = () => api.get.mock.calls.filter(([url]) => url === ROUTE).length;

beforeEach(() => { jest.clearAllMocks(); });

// Two requests wait. The provider accepts the second; that is saved, but the list read after it fails, so the card
// keeps the last list and offers Try again. Try again is pressed and its read is still out when the provider accepts
// the first request, which is saved and reads the list itself. Returns how to answer the Try again read.
const tryAgainStillOut = async () => {
  let answer;
  const early = new Promise((resolve, reject) => { answer = { with: resolve, failing: reject }; });
  api.get.mockResolvedValueOnce(list(FIRST, SECOND))                                  // the card's first read
    .mockRejectedValueOnce(serverFailed())                                            // the read after the second is accepted
    .mockReturnValueOnce(early)                                                       // Try again: served now, answered last
    .mockResolvedValueOnce(list({ ...FIRST, ...ACCEPTED }, { ...SECOND, ...ACCEPTED }));   // the read after the first is accepted
  api.post.mockResolvedValueOnce({ data: { ...SECOND, ...ACCEPTED } }).mockResolvedValueOnce({ data: { ...FIRST, ...ACCEPTED } });
  render(<ProviderServiceRequestsCard />);
  fireEvent.click(await screen.findByTestId("provider-service-request-accept-psr_2"));
  const failed = await screen.findByTestId("provider-service-requests-failed");
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(listReads()).toBe(3));
  fireEvent.click(screen.getByTestId("provider-service-request-accept-psr_1"));
  await waitFor(() => expect(screen.getByTestId("provider-service-request-psr_1")).toHaveTextContent("Accepted"));
  expect(screen.queryByTestId("provider-service-requests-failed")).not.toBeInTheDocument();
  expect(listReads()).toBe(4);
  return answer;
};

test("Try again's read, answered after a decision's own list read, does not put the request back as waiting", async () => {
  const answer = await tryAgainStillOut();
  // It was served before the first request was accepted, so it still has it waiting.
  await act(async () => { answer.with(list(FIRST, { ...SECOND, ...ACCEPTED })); await settle(); });
  expect(screen.getByTestId("provider-service-request-psr_1")).toHaveTextContent("Accepted");
  expect(screen.getByTestId("provider-service-request-psr_1")).not.toHaveTextContent("Waiting for your answer");
  expect(screen.queryByTestId("provider-service-request-accept-psr_1")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("Try again's read, failing after a decision's own list read, does not mark the fresh list as not loaded", async () => {
  const answer = await tryAgainStillOut();
  await act(async () => { answer.failing(serverFailed()); await settle(); });
  expect(screen.queryByTestId("provider-service-requests-failed")).not.toBeInTheDocument();
  expect(screen.getByTestId("provider-service-request-psr_1")).toHaveTextContent("Accepted");
});
