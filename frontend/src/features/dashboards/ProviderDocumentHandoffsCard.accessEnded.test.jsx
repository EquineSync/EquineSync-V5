// FF-26-R006: a handoff on a horse the provider no longer holds a grant for stays in the provider's list, because its
// recipients keep reading it until the provider withdraws it. The server answers such a row from what the handoff
// stored when it was made (core/provider_document_handoffs.py: the horse's name then, counts of its stored lists, and
// access_ended), with no ids, so the row says what it can from those and offers Withdraw while it is active.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const PURPOSES = ["visit_results", "certificate", "care_instructions", "follow_up", "other"];
const ENDS = "If your access to a horse ends, its handoffs stay in this list so you can still withdraw them; until you do, their recipients keep them.";
// The row exactly as the server answers it once the provider's grant on the horse has ended.
const ended = (over = {}) => ({ id: "pdh3", horse_name: "Comet", purpose: "visit_results", purpose_note: null, status: "active",
  created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null, document_count: 2, recipient_count: 1, access_ended: true, ...over });
const serve = (items) => api.get.mockImplementation((url) => (url === HANDOFFS
  ? Promise.resolve({ data: { items, purposes: PURPOSES } })
  : Promise.reject(Object.assign(new Error("status 404"), { response: { status: 404, data: { detail: "Not found" } } }))));
const show = (granted = true) => render(<ProviderDocumentHandoffsCard granted={granted} messagingGranted={granted} horses={[{ id: "h1", name: "Dart" }]} />);

beforeEach(() => { jest.clearAllMocks(); });

test("an active row on a horse no longer shared says so in words, with what was handed off, and offers Withdraw", async () => {
  serve([ended()]);
  show();
  const row = await screen.findByTestId("provider-document-handoff-pdh3");
  expect(row).toHaveTextContent("Comet · Visit results");
  expect(row).toHaveTextContent("2 documents handed off · to 1 person");
  expect(row).not.toHaveTextContent("can no longer be opened");
  expect(within(row).getByTestId("provider-document-handoff-status-pdh3").textContent).toBe("Active · your access to this horse has ended");
  expect(within(row).getByTestId("provider-document-handoff-withdraw-pdh3")).toBeInTheDocument();
});

test("the card says the handoffs stay when access ends, and no longer that they leave the list", async () => {
  serve([ended()]);
  show();
  const card = await screen.findByTestId("provider-document-handoffs");
  expect(card).toHaveTextContent(ENDS);
  expect(card).not.toHaveTextContent("leave this list");
  expect(card).not.toHaveTextContent("can no longer be withdrawn here");
});

test("withdrawing it asks first, then shows it withdrawn with its date and no Withdraw", async () => {
  serve([ended()]);
  api.post.mockResolvedValueOnce({ data: ended({ status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00" }) });
  show();
  fireEvent.click(await screen.findByTestId("provider-document-handoff-withdraw-pdh3"));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-yes-pdh3"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${HANDOFFS}/pdh3/withdraw`, {}, {}));
  await waitFor(() => expect(screen.getByTestId("provider-document-handoff-status-pdh3")).toHaveTextContent(/^Withdrawn /));
  expect(screen.getByTestId("provider-document-handoff-status-pdh3")).not.toHaveTextContent("access");
  expect(screen.queryByTestId("provider-document-handoff-withdraw-pdh3")).toBeNull();
  expect(screen.getByTestId("provider-document-handoff-pdh3")).toHaveTextContent("2 documents handed off · to 1 person");
});

test("a withdrawn row on a horse no longer shared shows Withdrawn and its date", async () => {
  serve([ended({ status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00", recipient_count: 3, document_count: 1 })]);
  show();
  const row = await screen.findByTestId("provider-document-handoff-pdh3");
  expect(within(row).getByTestId("provider-document-handoff-status-pdh3")).toHaveTextContent(/^Withdrawn /);
  expect(row).toHaveTextContent("1 document handed off · to 3 people");
  expect(within(row).queryByRole("button")).toBeNull();
});

test("the same row shows, with Withdraw, where the account can no longer make a handoff", async () => {
  serve([ended()]);
  show(false);
  const row = await screen.findByTestId("provider-document-handoff-pdh3");
  expect(within(row).getByTestId("provider-document-handoff-status-pdh3").textContent).toBe("Active · your access to this horse has ended");
  expect(within(row).getByTestId("provider-document-handoff-withdraw-pdh3")).toBeInTheDocument();
  expect(screen.getByTestId("provider-document-handoffs")).toHaveTextContent(ENDS);
});
