// Providers Phase 4a: the provider's recommendations page. Rows have core/provider_recommendations.provider_view's keys.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderRecommendations from "./ProviderRecommendations";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const KINDS = [{ value: "medication", label: "Medication", barn_decides: true },
  { value: "exercise", label: "Exercise", barn_decides: false }];
const row = (over = {}) => ({ id: "prec_1", horse_id: "h1", horse_name: "Bella", kind: "exercise", kind_label: "Exercise",
  text: "Hand walk 10 minutes", medication: null, status: "open", created_at: "2026-11-09T10:00:00+00:00",
  decided_at: null, withdrawn_at: null, decline_explanation: null, barn_decides: false, ...over });
const serve = (items = [row()]) => api.get.mockImplementation((url) => Promise.resolve({ data: url === "/service-provider/operating-center"
  ? { shared_horses: [{ id: "h1", name: "Bella" }], recommendations_enabled: true } : { items, kinds: KINDS } }));
const show = () => render(<MemoryRouter><ProviderRecommendations /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

test("says it isn't available while the switch is off", async () => {
  api.get.mockImplementation(() => Promise.reject(Object.assign(new Error("404"), { response: { status: 404 } })));
  show();
  expect(await screen.findByTestId("recommendations-off")).toHaveTextContent("aren't available yet");
});

test("lists the provider's own, with their status in words, and withdraws an open one", async () => {
  serve([row(), row({ id: "prec_2", status: "declined", decline_explanation: "Not while she's on box rest." })]);
  api.post.mockResolvedValue({ data: row({ status: "withdrawn" }) });
  show();
  expect(await screen.findByTestId("recommendation-prec_1")).toHaveTextContent("Waiting for a decision");
  expect(screen.getByTestId("recommendation-prec_2")).toHaveTextContent("Declined");
  expect(screen.getByTestId("recommendation-why-prec_2")).toHaveTextContent("Their reason: Not while she's on box rest.");
  expect(screen.queryByTestId("recommendation-withdraw-prec_2")).toBeNull();     // decided: nothing to withdraw
  fireEvent.click(screen.getByTestId("recommendation-withdraw-prec_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/recommendations/prec_1/withdraw"));
});

test("a medication asks for the order's fields, says barn management decides too, and sends them", async () => {
  serve([]);
  api.post.mockResolvedValue({ data: row({ kind: "medication" }) });
  show();
  await screen.findByTestId("recommendation-form");
  fireEvent.change(screen.getByTestId("recommendation-horse"), { target: { value: "h1" } });
  fireEvent.change(screen.getByTestId("recommendation-kind"), { target: { value: "medication" } });
  expect(screen.getByTestId("recommendation-barn-decides")).toHaveTextContent("barn management decides too");
  const send = screen.getByTestId("recommendation-send");
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByTestId("recommendation-med-name"), { target: { value: " Bute " } });
  fireEvent.change(screen.getByTestId("recommendation-med-dosage"), { target: { value: "1 g" } });
  fireEvent.change(screen.getByTestId("recommendation-med-frequency"), { target: { value: "twice daily" } });
  expect(send).not.toBeDisabled();
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/service-provider/recommendations", { horse_id: "h1", kind: "medication",
    text: null, medication: { name: "Bute", dosage: "1 g", frequency: "twice daily" } }]);
  expect(await screen.findByTestId("recommendation-notice")).toHaveTextContent("Nothing changes until it's accepted");
});

test("an owner-only kind needs its text and doesn't say the barn decides", async () => {
  serve([]);
  show();
  await screen.findByTestId("recommendation-form");
  fireEvent.change(screen.getByTestId("recommendation-horse"), { target: { value: "h1" } });
  fireEvent.change(screen.getByTestId("recommendation-kind"), { target: { value: "exercise" } });
  expect(screen.queryByTestId("recommendation-barn-decides")).toBeNull();
  expect(screen.getByTestId("recommendation-send")).toBeDisabled();
  fireEvent.change(screen.getByTestId("recommendation-text"), { target: { value: "Hand walk" } });
  expect(screen.getByTestId("recommendation-send")).not.toBeDisabled();
});

test("a refusal says why in the server's words", async () => {
  serve([]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have an open exercise recommendation for this horse." } } });
  show();
  await screen.findByTestId("recommendation-form");
  fireEvent.change(screen.getByTestId("recommendation-horse"), { target: { value: "h1" } });
  fireEvent.change(screen.getByTestId("recommendation-kind"), { target: { value: "exercise" } });
  fireEvent.change(screen.getByTestId("recommendation-text"), { target: { value: "Hand walk" } });
  fireEvent.click(screen.getByTestId("recommendation-send"));
  expect(await screen.findByTestId("recommendation-notice")).toHaveTextContent("already have an open exercise");
});

test("one closed by a horse merge says it was combined, in words, with nothing to withdraw", async () => {
  serve([row({ id: "prec_3", status: "merged", merged_at: "2026-11-09T12:00:00+00:00" })]);
  show();
  expect(await screen.findByTestId("recommendation-prec_3")).toHaveTextContent("Combined with your other one after a horse merge");
  expect(screen.queryByTestId("recommendation-withdraw-prec_3")).toBeNull();
});

test("an accepted medication the barn made an order says so (4c)", async () => {
  serve([row({ kind: "medication", kind_label: "Medication", status: "accepted", on_medication_list: true,
    medication: { name: "Bute", dosage: "1 g", frequency: "twice daily" } }), row({ id: "prec_2", status: "accepted" })]);
  show();
  expect(await screen.findByTestId("recommendation-on-list-prec_1")).toHaveTextContent("The barn added it to its medication list.");
  expect(screen.queryByTestId("recommendation-on-list-prec_2")).toBeNull();
});
