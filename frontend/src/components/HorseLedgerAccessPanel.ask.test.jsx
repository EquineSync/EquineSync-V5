// Providers 5b: a provider asks the owner side for more time on their ledger access. The owner's panel shows the
// request on that access, opens the 5a extension with the date asked for, or declines with optional words that are
// sent to the provider. The provider's card (on their horses page) asks, withdraws, and says how it was answered,
// never by whom. Shapes as core/provider_access_requests.py returns them.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => (s ? s.slice(0, 10) : s) }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
const mockExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: mockExecute, disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import { toast } from "sonner";
import HorseLedgerAccessPanel, { MyLedgerAccessCard } from "./HorseLedgerAccessPanel";

const grant = (over = {}) => ({
  id: "g1", status: "active", category: "provider", category_label: "Vet, farrier, or other provider",
  grantee: { full_name: "Vic", role: "veterinarian" }, created_at: "2026-11-01T00:00:00Z", ends_at: "2026-12-01T12:00:00Z",
  redactions: [], in_effect: true, can_extend: true, history: [], ...over });
const panel = (items) => ({ data: { items, viewer_role: "owner", owner_controls: true, listing: { state: "not_listed" },
  no_hide_rule: "x", categories: [], redactions: [], custodian_removals: [] } });
const ask = { id: "pareq_1", grant_id: "g1", status: "open", ends_at: "2027-01-15T12:00:00Z", current_ends_at: "2026-12-01T12:00:00Z",
  note: "Recheck after the nerve block.", asked_at: "2026-11-11T00:00:00Z", provider: { full_name: "Vic", role: "veterinarian" } };
const serveOwner = (asks = [ask], over = {}) => api.get.mockImplementation((url) => {
  if (url.endsWith("/access-requests")) return Promise.resolve({ data: { items: asks } });
  return Promise.resolve(panel([grant(over)]));
});

beforeEach(() => {
  jest.clearAllMocks();
  mockExecute.mockResolvedValue({ data: { ok: true } });
  api.post.mockResolvedValue({ data: {} });
});

// ---- the owner's panel ------------------------------------------------------------------------------------------

test("the owner sees a provider's request on that access, in the provider's words", async () => {
  serveOwner();
  render(<HorseLedgerAccessPanel horseId="h1" />);
  const shown = await screen.findByTestId("ledger-access-ask-pareq_1");
  expect(shown).toHaveTextContent("Vic asked for this access to last until 2027-01-15.");
  expect(screen.getByTestId("ledger-access-ask-note-pareq_1")).toHaveTextContent("They said: Recheck after the nerve block.");
  expect(shown).toHaveTextContent("Nothing changes until you extend it.");
  expect(api.get).toHaveBeenCalledWith("/horses/h1/access-requests");
});

test("requests are read only where the server offers extending, so nobody else asks the route", async () => {
  serveOwner([ask], { can_extend: false });
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await screen.findByTestId("ledger-grant-g1");
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/access-requests"))).toEqual([]);
  expect(screen.queryByTestId("ledger-access-ask-pareq_1")).toBeNull();
});

test("reviewing a request opens the owner's extension with the date asked for, confirmed as any extension is", async () => {
  serveOwner();
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-access-ask-review-pareq_1"));
  expect(screen.getByTestId("ledger-extend-form-g1")).toBeInTheDocument();
  const asked = new Date(ask.ends_at);
  const day = `${asked.getFullYear()}-${String(asked.getMonth() + 1).padStart(2, "0")}-${String(asked.getDate()).padStart(2, "0")}`;
  expect(screen.getByTestId("ledger-extend-to")).toHaveValue(day);
  expect(screen.queryByTestId("ledger-extend-confirm")).toBeNull();   // reviewed first, as 5a requires
  expect(mockExecute).not.toHaveBeenCalled();
});

test("declining sends the owner's optional words, says the provider is told, and reloads", async () => {
  serveOwner();
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await screen.findByTestId("ledger-access-ask-pareq_1");
  const readsBefore = api.get.mock.calls.filter(([url]) => url.endsWith("/access-requests")).length;
  await userEvent.click(await screen.findByTestId("ledger-access-ask-decline-pareq_1"));
  expect(screen.getByTestId("ledger-access-decline-form-pareq_1")).toHaveTextContent(
    "This is sent to the provider; it doesn't say who declined.");
  await userEvent.type(screen.getByTestId("ledger-access-decline-words"), "  The work-up is done.  ");
  await userEvent.click(screen.getByTestId("ledger-access-decline-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/access-requests/pareq_1/decline", { explanation: "The work-up is done." }, {}));
  expect(toast.success).toHaveBeenCalledWith("Declined. The provider is told, without your name.");
  // the panel reloads, and with it the requests (the declined one goes)
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.endsWith("/access-requests")).length)
    .toBeGreaterThan(readsBefore));
});

test("declining with no words sends none", async () => {
  serveOwner();
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-access-ask-decline-pareq_1"));
  await userEvent.click(screen.getByTestId("ledger-access-decline-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/access-requests/pareq_1/decline", {}, {}));
});

// ---- the provider's card ----------------------------------------------------------------------------------------

const mine = [{ id: "g1", horse_id: "h1", horse: { id: "h1", name: "Bella" }, category_label: "Vet, farrier, or other provider" }];
const offer = (over = {}) => ({ grant_id: "g1", horse_id: "h1", horse_name: "Bella", ends_at: "2026-12-01T12:00:00Z",
  request: null, can_ask: true, ask_after_visit: false, ...over });
const serveProvider = (offers) => api.get.mockImplementation((url) => {
  if (url === "/me/ledger-access") return Promise.resolve({ data: { items: mine } });
  if (url === "/service-provider/access-requests") {
    return offers instanceof Error ? Promise.reject(offers) : Promise.resolve({ data: { items: offers } });
  }
  return Promise.reject(new Error(`unexpected ${url}`));
});

test("a provider asks for a later date, with optional words for the owner", async () => {
  serveProvider([offer()]);
  render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-g1")).toHaveTextContent("Access until 2026-12-01.");
  await userEvent.click(screen.getByTestId("my-ledger-ask-open-g1"));
  const to = screen.getByTestId("my-ledger-ask-to");
  const end = new Date("2026-12-01T12:00:00Z"); end.setDate(end.getDate() + 1);
  expect(to).toHaveAttribute("min", `${end.getFullYear()}-${String(end.getMonth() + 1).padStart(2, "0")}-${String(end.getDate()).padStart(2, "0")}`);
  await userEvent.type(to, "2027-01-15");
  await userEvent.type(screen.getByTestId("my-ledger-ask-note"), "Recheck after the nerve block.");
  await userEvent.click(screen.getByTestId("my-ledger-ask-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/access-requests", {
    grant_id: "g1", ends_at: new Date("2027-01-15T23:59:59").toISOString(), note: "Recheck after the nerve block." }));
  expect(toast.success).toHaveBeenCalledWith("Asked. The owner is told.");
});

test("a waiting request says so and may be withdrawn", async () => {
  serveProvider([offer({ can_ask: false, request: { id: "pareq_1", status: "open", ends_at: "2027-01-15T12:00:00Z" } })]);
  render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-status-g1")).toHaveTextContent(
    "You asked for access until 2027-01-15. The owner decides; nothing changes until they extend it.");
  expect(screen.queryByTestId("my-ledger-ask-open-g1")).toBeNull();
  await userEvent.click(screen.getByTestId("my-ledger-ask-withdraw-g1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/access-requests/pareq_1/withdraw"));
});

test("a decline reads in the owner side's words, and the next ask waits for a visit", async () => {
  serveProvider([offer({ can_ask: false, ask_after_visit: true,
    request: { id: "pareq_1", status: "declined", decided_at: "2026-11-12T00:00:00Z", explanation: "The work-up is done." } })]);
  render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-status-g1")).toHaveTextContent(
    "The owner side declined more time on 2026-11-12. They said: The work-up is done.");
  expect(screen.getByTestId("my-ledger-ask-after-visit-g1")).toHaveTextContent("after your next completed visit");
  expect(screen.queryByTestId("my-ledger-ask-open-g1")).toBeNull();
});

test("an extension and a request that no longer applies each say so", async () => {
  serveProvider([offer({ request: { id: "pareq_1", status: "extended", extended_to: "2027-01-10T12:00:00Z" } })]);
  const { unmount } = render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-status-g1")).toHaveTextContent("The owner extended your access to 2027-01-10.");
  unmount();
  serveProvider([offer({ request: { id: "pareq_2", status: "lapsed" } })]);
  render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-status-g1")).toHaveTextContent("no longer applies");
});

test("with the switch off the provider's page shows no card, and the owner portal's card never asks", async () => {
  serveProvider(Object.assign(new Error("404"), { response: { status: 404 } }));
  const { unmount } = render(<MyLedgerAccessCard askForTime />);
  await act(async () => {});   // both reads settle: the access list arrives, asking is refused (switched off)
  expect(api.get).toHaveBeenCalledWith("/service-provider/access-requests");
  expect(screen.queryByTestId("my-ledger-access-card")).toBeNull();   // dormant: the page is as it was
  unmount();
  jest.clearAllMocks();
  serveProvider([offer()]);
  render(<MyLedgerAccessCard />);
  await screen.findByTestId("my-ledger-grant-g1");
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/me/ledger-access"]);
});

test("with asking on, a failed reread keeps the card and what it showed", async () => {
  serveProvider([offer()]);
  render(<MyLedgerAccessCard askForTime />);
  expect(await screen.findByTestId("my-ledger-ask-g1")).toBeInTheDocument();
  api.get.mockImplementation((url) => (url === "/service-provider/access-requests"
    ? Promise.reject(Object.assign(new Error("offline"), { response: undefined }))
    : Promise.resolve({ data: { items: mine } })));
  api.post.mockRejectedValue(Object.assign(new Error("offline"), { response: undefined }));
  await userEvent.click(screen.getByTestId("my-ledger-ask-open-g1"));
  await userEvent.type(screen.getByTestId("my-ledger-ask-to"), "2027-01-15");
  await userEvent.click(screen.getByTestId("my-ledger-ask-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  await act(async () => {});
  expect(screen.getByTestId("my-ledger-access-card")).toBeInTheDocument();
  expect(screen.getByTestId("my-ledger-ask-g1")).toBeInTheDocument();
});
