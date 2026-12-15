// FF-46-R010, payer side: where focus goes when a browser drops it while a step is out. The pressed button is turned
// off until the answer is in, and Chrome then drops focus to the page. jsdom leaves it on the button, so a test that
// does not drop it can pass on useFocusMoves' other move, made when what had focus is taken off the page.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { api } from "../../lib/api";
import OwnerProviderInvoicesCard from "../../components/OwnerProviderInvoicesCard";

jest.mock("../../lib/api", () => {
  const actual = jest.requireActual("../../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockConfig = { _expectedUser: "payer-1", _expectedBarn: "barn-1" };
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
const mockUser = { id: "payer-1" };
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig, locked: false, user: mockUser }),
}));

const INV = {
  id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open",
  items: [{ description: "Farm call", amount: 300 }],
};
// As core/dispute_cases stores a complaint with one remedy offered (offer_remedy), and then accepted (decide_remedy).
const REWORK = { id: "rmd_w", kind: "rework", detail: "I will come back to re-shoe", state: "offered", offered_by: "prov-1", offered_at: "2026-12-02T10:00:00Z" };
const complaint = (remedy, version) => ({
  id: "dsp-1", kind: "service_complaint", source: "provider_invoice", status: "under_review", version, invoice_id: "pinv-1",
  opened_by: "payer-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The shoe came loose", horse_id: "h1",
  lines: [], disputed_amount: 0, protective_hold: false, links: [{ type: "invoice", id: "pinv-1", verified: true }],
  evidence: [], responses: [], information_requests: [], outcome: null, outcome_history: [], treatment: null,
  remedies: [remedy], events: [{ step: "intake", at: "2026-12-01T10:00:00Z" }], created_at: "2026-12-01T10:00:00Z", closed_at: null,
});

const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed
// What Chrome does to a focused button that is turned off. blur() does nothing to one in jsdom, so focus is put on
// something that is then removed, which leaves it on the page.
const dropFocus = () => {
  const passing = document.body.appendChild(document.createElement("input"));
  passing.focus();
  passing.remove();
};

test("a step answered after the browser dropped focus from its button: nothing takes it while the step is out, then it goes to what came of it", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: [INV] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return Promise.resolve({ data: { items: [complaint(REWORK, 5)], kinds: ["service_complaint"] } });
    return Promise.resolve({ data: [] });
  });
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId("payer-dispute-toggle-dsp-1"));
  press(screen.getByTestId("dispute-remedy-accept-rmd_w"));
  const confirm = screen.getByTestId("dispute-remedy-accept-rmd_w-confirm");
  press(confirm);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(confirm).toBeDisabled();
  dropFocus();
  expect(document.body).toHaveFocus();
  expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();   // there is nothing to go to yet
  await act(async () => {
    answer({ data: complaint({ ...REWORK, state: "accepted", decided_at: "2026-12-03T10:00:00Z" }, 6) });
  });
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent("Accepted.");
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveFocus();
});
