// FF-26-R006: a provider whose account no longer grants document uploads keeps the handoffs already made, and their
// recipients keep reading them. The list and the withdrawal ask only for a provider account (routes/provider_documents.py),
// so the card still lists them with Withdraw. Making a handoff still needs the capability, so no form is drawn and
// nothing the form would use is read.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const HORSES = [{ id: "h1", name: "Comet" }];
const PURPOSES = ["visit_results", "certificate", "care_instructions", "follow_up", "other"];
const CLOSED = "You can't hand off more documents on this account right now.";
const handoff = (over = {}) => ({ id: "pdh1", horse_id: "h1", horse_name: "Comet", barn_id: "b1", purpose: "visit_results",
  purpose_note: null, document_ids: ["d1", "d4"], recipient_user_ids: ["o1"], status: "active",
  created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null, openable_documents: 2, ...over });
const withdrawn = (over = {}) => handoff({ status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00", openable_documents: null, ...over });
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const answer = (items) => Promise.resolve({ data: { items, purposes: PURPOSES } });
const serve = (items) => api.get.mockImplementation((url) => (url === HANDOFFS ? answer(items) : Promise.reject(refused(404, "Not found"))));
const card = (granted) => <ProviderDocumentHandoffsCard granted={granted} messagingGranted={granted} horses={HORSES} />;

beforeEach(() => { jest.clearAllMocks(); });

test("without the capability the card says who can still open a handed-off document", async () => {
  serve([handoff()]);
  render(card(false));
  const shown = await screen.findByTestId("provider-document-handoffs");
  expect(shown).toHaveTextContent("The people you handed documents to can open a document only while you keep the handoff");
  expect(shown).toHaveTextContent("and they are still the horse's owner, its trainer or an admin or manager of its barn. Nobody is notified.");
});

test("with handoffs, the card lists them with Withdraw under what the account can't do, and reads nothing else", async () => {
  serve([handoff(), withdrawn({ id: "pdh2", document_ids: ["d9"] })]);
  render(card(false));
  const shown = await screen.findByTestId("provider-document-handoffs");
  expect(within(shown).getByRole("heading", { level: 2 })).toHaveTextContent(/^Your handoffs$/);
  // Withdrawn rows are listed too and have no Withdraw, so the sentence names the active ones.
  expect(screen.getByTestId("provider-document-handoffs-closed").textContent).toBe(`${CLOSED} You can still withdraw the active ones below.`);
  expect(shown).toHaveTextContent("Nobody is notified.");
  expect(within(shown).getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent(/^Active$/);
  expect(within(shown).getByTestId("provider-document-handoff-withdraw-pdh1")).toBeInTheDocument();
  expect(within(shown).getByTestId("provider-document-handoff-status-pdh2")).toHaveTextContent(/^Withdrawn /);
  // Nothing about making one: no form, no heading for it, none of its words.
  expect(screen.queryByTestId("provider-document-handoff-form")).toBeNull();
  expect(shown).not.toHaveTextContent("Hand documents to someone");
  expect(shown).not.toHaveTextContent("Choose some of your uploaded documents");
  await settle();
  expect(api.get.mock.calls).toEqual([[HANDOFFS, {}]]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["no handoffs", () => answer([])],
  ["a 404 (the switch is off)", () => Promise.reject(refused(404, "Not found"))],
  ["a refusal", () => Promise.reject(refused(403, "Service provider account required"))],
  ["a server error", () => Promise.reject(Object.assign(new Error("status 500"), { response: { status: 500, data: "Internal Server Error" } }))],
  ["a lost connection", () => Promise.reject(new Error("Network Error"))],
  ["an answer that is not a list", () => Promise.resolve({ data: {} })],
])("%s: nothing shows, and the list was the only thing asked for", async (_, listAnswer) => {
  api.get.mockImplementation(listAnswer);
  const { container } = render(card(false));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(HANDOFFS, {}));
  await settle();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
});

test("a handoff is withdrawn without the capability, and with none left active the card stops saying one can be", async () => {
  serve([handoff()]);
  api.post.mockResolvedValueOnce({ data: withdrawn() });
  render(card(false));
  fireEvent.click(await screen.findByTestId("provider-document-handoff-withdraw-pdh1"));
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-yes-pdh1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${HANDOFFS}/pdh1/withdraw`, {}, {}));
  await waitFor(() => expect(screen.getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent(/^Withdrawn /));
  expect(screen.getByTestId("provider-document-handoffs-closed").textContent).toBe(CLOSED);
  expect(screen.queryByTestId("provider-document-handoff-withdraw-pdh1")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("with only withdrawn handoffs the card does not say one can be withdrawn", async () => {
  serve([withdrawn()]);
  render(card(false));
  expect((await screen.findByTestId("provider-document-handoffs-closed")).textContent).toBe(CLOSED);
});

test("when the account gains or loses the capability the form follows, and the list is not read again", async () => {
  serve([handoff()]);
  const { rerender } = render(card(false));
  await screen.findByTestId("provider-document-handoffs-closed");
  rerender(card(true));
  expect(await screen.findByTestId("provider-document-handoff-form")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-document-handoffs-closed")).toBeNull();
  expect(screen.getByTestId("provider-document-handoffs")).toHaveTextContent("Hand documents to someone");
  rerender(card(false));
  expect(screen.queryByTestId("provider-document-handoff-form")).toBeNull();
  expect(screen.getByTestId("provider-document-handoffs-closed")).toBeInTheDocument();
  await settle();
  expect(api.get.mock.calls).toEqual([[HANDOFFS, {}]]);
});
