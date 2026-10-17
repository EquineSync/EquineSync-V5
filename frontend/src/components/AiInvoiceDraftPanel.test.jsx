import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiInvoiceDraftPanel from "./AiInvoiceDraftPanel";
import { api } from "../lib/api";
import { keepInvoicePreparation } from "../lib/aiInvoicePreparationRecovery";
jest.mock("../lib/aiInvoicePreparationRecovery", () => ({ keepInvoicePreparation: jest.fn() }));

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a> }));
let mockUser; let mockRecovery; let mockReady;
const mockPreserve = jest.fn();
const mockComplete = jest.fn();
const mockOpenDraft = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  mockRecovery = options;
  return { ready: mockReady, preserve: mockPreserve, complete: mockComplete, status: "saved" };
} }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <span>Private recovery</span> }));
const ROOT = "/billing/ai-invoice-drafts";
const hash = (letter) => letter.repeat(64);
const scope = { owner_id: "payer", horse_id: "horse", rider_id: null, student_profile_id: null,
  payer_assignment_id: null, payer_assignment_version: null, billing_agreement_id: null,
  service_from: "2026-10-01", service_through: "2026-10-31" };
const evidence = (id = "one", extra = {}) => ({ key: id, id: `service-${id}`, kind: "lesson", version: hash("a"),
  label: `Lesson ${id}`, service_date: "2026-10-16", service_through: "2026-10-16", status: "completed", flags: [],
  configured_lines: [], payer_id: "payer", issuer_id: "barn", ...extra });
const unit = (id = "one", extra = {}) => ({ id, version: hash("b"), evidence: evidence(id), state: "unreviewed",
  suggestion: { description: `Suggested lesson ${id}`, questions: ["Confirm the agreed rate."] }, review: null, reviewed_version: null, ...extra });
const prep = (units = [unit()], extra = {}) => ({ id: "preparation", version: hash("c"), scope: { ...scope }, state: "unconfirmed", units, ...extra });
let current; let sourceRows; let capability; let payerRows;
const clone = (value) => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
beforeEach(() => {
  jest.clearAllMocks(); mockRecovery = null; mockReady = true;
  mockUser = { id: "issuer", barn_id: "barn", barn_name: "Synthetic Facility", role: "barn_manager" };
  current = prep(); sourceRows = [evidence()];
  capability = { available: true, issuer_kind: "facility", issuer_id: "barn", effect: "unsent_invoice_drafts_only" };
  payerRows = [{ id: "payer", full_name: "Synthetic Payer" }];
  mockPreserve.mockResolvedValue(true);
  mockComplete.mockResolvedValue(true); keepInvoicePreparation.mockResolvedValue(true);
  mockOpenDraft.mockResolvedValue(true);
  api.get.mockImplementation(async (path) => {
    if (path === `${ROOT}/capabilities`) return { data: capability };
    if (path === "/invoices/payers") return { data: payerRows };
    if (path === "/horses") return { data: [{ id: "horse", owner_id: "payer", name: "Juniper" }] };
    if (path === `${ROOT}/preparation`) return { data: { preparation: clone(current) } };
    if (path === ROOT) return { data: { preparations: [{ id: "preparation", state: "unconfirmed", service_from: scope.service_from, service_through: scope.service_through, unit_count: current.units.length, completed_count: 0 }] } };
    throw new Error(`Unexpected GET ${path}`);
  });
  api.post.mockImplementation(async (path, body) => {
    if (path === `${ROOT}/context`) return { data: { scope: body, sources: sourceRows } };
    if (path === ROOT) { current.scope = clone(body.scope); return { data: { preparation: clone(current) } }; }
    if (path === `${ROOT}/preparation/review`) {
      current = { ...current, version: hash("d"), units: current.units.map((u) => {
        const line = body.lines.find((l) => l.id === u.id);
        return line ? { ...u, state: line.disposition, review: clone(line), evidence: u.current_evidence || u.evidence,
          evidence_changed: false, reviewed_version: hash("e") } : u;
      }) };
      return { data: { preparation: clone(current), command: { request_id: body.request_id, action: "review", state: "completed" } } };
    }
    if (path === `${ROOT}/preparation/confirm`) {
      const outcomes = Object.keys(body.units).map((id) => ({ unit_id: id, state: "completed", invoice_id: `invoice-${id}`, invoice_number: id === "one" ? "INV0001" : "INV0002" }));
      current = { ...current, version: hash("f"), units: current.units.map((u) => outcomes.some((o) => o.unit_id === u.id) ?
        { ...u, state: "completed", outcome: outcomes.find((o) => o.unit_id === u.id) } : u) };
      return { data: { preparation: clone(current), command: { request_id: body.request_id, action: "confirm", state: "completed", outcomes } } };
    }
    throw new Error(`Unexpected POST ${path}`);
  });
});
async function open() {
  render(<AiInvoiceDraftPanel onOpenDraft={mockOpenDraft} />);
  fireEvent.click(await screen.findByText("Open AI draft preparation"));
  await screen.findByRole("option", { name: "Synthetic Payer" });
}
async function context() {
  await open();
  fireEvent.change(screen.getByLabelText("Adult payer"), { target: { value: "payer" } });
  fireEvent.change(screen.getByLabelText("Horse (optional)"), { target: { value: "horse" } });
  fireEvent.change(screen.getByLabelText("Service from"), { target: { value: "2026-10-01" } });
  fireEvent.change(screen.getByLabelText("Service through"), { target: { value: "2026-10-31" } });
  fireEvent.click(screen.getByText("Load service context"));
  await screen.findByLabelText("Select Lesson one");
}
async function prepare() {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one"));
  fireEvent.click(screen.getByText("Prepare private suggestions"));
  await screen.findByRole("region", { name: "Review Lesson one" });
  await waitFor(() => expect(mockRecovery.value.pendingConfirmation).toBeNull());
}
async function review(id = "one") {
  const region = within(screen.getByRole("region", { name: `Review Lesson ${id}` }));
  fireEvent.change(region.getByLabelText("Decision"), { target: { value: "reviewed" } });
  for (const [label, value] of [["Quantity", "2"], ["Unit", "lessons"], ["Agreed unit rate (USD)", "25"], ["Agreed-rate source", "Reviewed client agreement"]])
    fireEvent.change(region.getByLabelText(label), { target: { value } });
  fireEvent.click(region.getByLabelText("I reviewed this service’s billability and agreed rate."));
  fireEvent.click(region.getByText("Save private review"));
  await waitFor(() => expect(region.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeEnabled());
}
function selectAndConfirm(id = "one") {
  fireEvent.click(within(screen.getByRole("region", { name: `Review Lesson ${id}` })).getByLabelText("Select this reviewed unit for an unsent invoice draft"));
  fireEvent.change(screen.getByLabelText("Draft issue date"), { target: { value: "2026-10-17" } });
  fireEvent.click(screen.getByLabelText("I confirm these exact reviewed units as unsent drafts."));
  fireEvent.click(screen.getByText("Save selected unsent drafts"));
}

test("default-off availability never opens recovery or reads finance choices", async () => {
  capability.available = false;
  render(<AiInvoiceDraftPanel />);
  await screen.findByText(/optional facility billing lane is unavailable/);
  expect(mockRecovery).toBeNull(); expect(api.get.mock.calls.map(([p]) => p)).toEqual([`${ROOT}/capabilities`]);
  expect(api.post).not.toHaveBeenCalled();
});
test.each(["groom", "trainer", "horse_owner", null])("%s makes no optional-lane API call", (role) => {
  mockUser = role ? { ...mockUser, role } : null;
  render(<AiInvoiceDraftPanel />); expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled(); expect(mockRecovery).toBeNull();
});
test.each(["minor_13_to_17", "under_13", "unknown"])("a %s facility-role account makes no lane call", (minor_status) => {
  mockUser = { ...mockUser, minor_status }; render(<AiInvoiceDraftPanel />); expect(api.get).not.toHaveBeenCalled(); expect(mockRecovery).toBeNull();
});
test("named unavailable lane discloses its reason and ordinary manual path", async () => {
  capability = { available: false, label: "AI invoice draft preparation", reason: "This lane is not activated.", manual_path: "/billing" };
  render(<AiInvoiceDraftPanel />); await screen.findByText("This lane is not activated.");
  expect(screen.getByRole("heading", { name: "AI invoice draft preparation" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Use manual Billing" })).toHaveAttribute("href", "/billing"); expect(mockRecovery).toBeNull();
});
test("a facility identity change unmounts private data and ignores the former response", async () => {
  const view = render(<AiInvoiceDraftPanel />); fireEvent.click(await screen.findByText("Open AI draft preparation"));
  await screen.findByRole("option", { name: "Synthetic Payer" });
  const oldRecovery = mockRecovery;
  act(() => oldRecovery.onRestore({ ...oldRecovery.value, preparationId: "preparation", scope, edits: { one: { ...unit(), description: "private former description" } } }));
  const reply = deferred(); api.get.mockReturnValueOnce(reply.promise); fireEvent.click(screen.getByText("Reload current preparation"));
  mockUser = { id: "other", barn_id: "other-barn", role: "groom" }; view.rerender(<AiInvoiceDraftPanel />);
  await act(async () => reply.resolve({ data: { preparation: current } })); expect(screen.queryByText("Suggested lesson one")).not.toBeInTheDocument();
  expect(screen.queryByText("Reload current preparation")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});
test("unavailable or malformed capabilities fail closed without provider-readiness claims", async () => {
  capability = { available: true, issuer_kind: "trainer_program" };
  render(<AiInvoiceDraftPanel />); await screen.findByText(/Manual Billing remains available/);
  expect(screen.queryByText("Open AI draft preparation")).not.toBeInTheDocument();
});
test("context and explicit source selection precede durable preparation; prices are never adopted", async () => {
  sourceRows[0].configured_lines = [{ description: "Configured", quantity: 99, unit_amount: "777" }];
  current.units[0].evidence = sourceRows[0];
  await context(); expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByText(/Configured reference only/)).toBeInTheDocument();
  expect(screen.getByText("Prepare private suggestions")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Select Lesson one")); fireEvent.click(screen.getByText("Prepare private suggestions"));
  await screen.findByLabelText("Agreed unit rate (USD)");
  expect(screen.getByLabelText("Agreed unit rate (USD)")).toHaveValue("");
  expect(screen.getByLabelText("Quantity")).toHaveValue("");
  const call = api.post.mock.calls[1]; expect(call[1]).toMatchObject({ scope, sources: [{ id: "service-one", kind: "lesson", version: hash("a") }] });
  expect(mockPreserve.mock.calls[0][0].pendingConfirmation.body).toEqual(call[1]);
  expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[1]);
  expect(mockRecovery.recordId).toBe("new"); expect(mockRecovery.adapter).toBe("ai_invoice_preparation");
});
test("only explicitly reviewed selected versions create unsent drafts, never send or pay", async () => {
  await prepare(); expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  await review(); selectAndConfirm();
  await screen.findByText(/INV0001 \(created as an unsent draft\)/);
  const body = api.post.mock.calls.at(-1)[1];
  expect(body).toMatchObject({ units: { one: hash("e") }, confirm_unsent_drafts: true, issue_date: "2026-10-17", due_date: null });
  expect(api.post.mock.calls.map(([path]) => path)).toEqual([`${ROOT}/context`, ROOT, `${ROOT}/preparation/review`, `${ROOT}/preparation/confirm`]);
  fireEvent.click(screen.getByRole("button", { name: "Open draft INV0001" }));
  await waitFor(() => expect(mockOpenDraft).toHaveBeenCalledWith("invoice-one"));
  expect(screen.queryByText(/invoice-one/)).not.toBeInTheDocument();
});
test("included and previously billed context cannot be selected", async () => {
  sourceRows[0].flags = ["included_service", "previously_billed"];
  await context(); expect(screen.getByLabelText("Select Lesson one")).toBeDisabled();
  expect(screen.getByText("Prepare private suggestions")).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(1);
});
test("editing a reviewed amount clears selection and group confirmation", async () => {
  await prepare(); await review();
  fireEvent.click(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft"));
  fireEvent.click(screen.getByLabelText("I confirm these exact reviewed units as unsent drafts."));
  fireEvent.change(screen.getByLabelText("Agreed unit rate (USD)"), { target: { value: "26" } });
  expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).not.toBeChecked();
  expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  expect(screen.getByLabelText("I reviewed this service’s billability and agreed rate.")).not.toBeChecked();
  expect(screen.getByLabelText("I confirm these exact reviewed units as unsent drafts.")).not.toBeChecked();
});
test("restored raw review remains unconfirmed after explicit reload", async () => {
  await prepare(); await review(); const saved = clone(mockRecovery.value);
  act(() => mockRecovery.onRestore(saved)); fireEvent.click(screen.getByText("Reload current preparation"));
  await screen.findByLabelText("Agreed unit rate (USD)");
  expect(screen.getByLabelText("Agreed unit rate (USD)")).toHaveValue("25");
  expect(screen.getByLabelText("I reviewed this service’s billability and agreed rate.")).not.toBeChecked();
  expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(3);
});
test("lost confirmation and missing receipt survive restore without a new key or POST", async () => {
  await prepare(); await review(); api.post.mockRejectedValueOnce(new Error("lost transport")); selectAndConfirm();
  await screen.findByText(/outcome could not be confirmed/); const saved = clone(mockRecovery.value); const exact = api.post.mock.calls.at(-1)[1];
  act(() => mockRecovery.onRestore(saved)); api.get.mockRejectedValueOnce({ response: { status: 404 } });
  fireEvent.click(screen.getByText("Check original request receipt")); await screen.findByText(/original receipt is unavailable/);
  expect(mockRecovery.value.pendingConfirmation.body).toEqual(exact); expect(api.post).toHaveBeenCalledTimes(4);
  expect(api.get.mock.calls.at(-1)[0]).toBe(`${ROOT}/preparation/commands/${exact.request_id}`);
});
test("lost preparation keeps generation identity and only uses its create receipt", async () => {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one")); api.post.mockRejectedValueOnce(new Error("lost"));
  fireEvent.click(screen.getByText("Prepare private suggestions")); await screen.findByText(/outcome could not be confirmed/);
  const exact = api.post.mock.calls.at(-1)[1]; api.get.mockResolvedValueOnce({ data: { preparation: clone(current) } });
  fireEvent.click(screen.getByText("Check original request receipt")); await screen.findByLabelText("Agreed unit rate (USD)");
  await waitFor(() => expect(mockRecovery.value.pendingConfirmation).toBeNull());
  expect(api.get.mock.calls.at(-1)[0]).toBe(`${ROOT}/create-receipts/${exact.request_id}`); expect(api.post).toHaveBeenCalledTimes(2);
});
test("private storage failure prevents preparation POST", async () => {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one")); mockPreserve.mockRejectedValueOnce(new Error("locked storage"));
  fireEvent.click(screen.getByText("Prepare private suggestions")); await screen.findByText(/Nothing was submitted/);
  expect(api.post).toHaveBeenCalledTimes(1); expect(mockRecovery.value.pendingConfirmation).toBeNull();
});
test("privacy lock erases private data and ignores a late generation response", async () => {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one")); const reply = deferred(); api.post.mockReturnValueOnce(reply.promise);
  fireEvent.click(screen.getByText("Prepare private suggestions")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  act(() => mockRecovery.onLock()); await act(async () => reply.resolve({ data: { preparation: current } }));
  expect(screen.getByRole("status")).toHaveTextContent("locked"); expect(screen.queryByText("Suggested lesson one")).not.toBeInTheDocument();
  expect(mockRecovery.value.preparationId).toBeNull();
});
test("rapid clicks reserve a single exact request before transport", async () => {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one")); const storage = deferred(); mockPreserve.mockReturnValueOnce(storage.promise);
  const button = screen.getByText("Prepare private suggestions"); fireEvent.click(button); fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1); await act(async () => storage.resolve(true));
  await screen.findByLabelText("Agreed unit rate (USD)"); expect(api.post).toHaveBeenCalledTimes(2);
});
test("refresh surfaces changed evidence and demands a newly reviewed version", async () => {
  await prepare(); await review(); current.units[0].current_evidence = evidence("one", { version: hash("f"), label: "Changed lesson" });
  current.units[0].evidence_changed = true;
  fireEvent.click(screen.getByText("Reload current preparation")); await screen.findByText(/Service evidence changed/);
  expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("I reviewed this service’s billability and agreed rate."));
  fireEvent.click(screen.getByText("Save private review"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(4)); expect(api.post.mock.calls.at(-1)[1].lines[0].source_version).toBe(hash("f"));
});
test("an exact rejected receipt clears pending and requires new review", async () => {
  await prepare(); await review(); api.post.mockImplementationOnce(async (_path, body) => ({ data: { preparation: current,
    command: { request_id: body.request_id, action: "confirm", state: "rejected", reason: "evidence_changed" } } }));
  selectAndConfirm(); await screen.findByText(/exact request was rejected/);
  expect(mockRecovery.value.pendingConfirmation).toBeNull(); expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  expect(screen.getByText("Save private review")).toBeDisabled();
  fireEvent.click(screen.getByText("Reload current preparation"));
  await waitFor(() => expect(screen.getByLabelText("I reviewed this service’s billability and agreed rate.")).not.toBeChecked());
  expect(screen.getByText("Save private review")).toBeDisabled();
});
test("a different command receipt cannot release the original pending request", async () => {
  await prepare(); await review(); api.post.mockImplementationOnce(async () => ({ data: { preparation: current,
    command: { request_id: "different-request", action: "confirm", state: "completed" } } })); selectAndConfirm();
  await screen.findByText(/outcome could not be confirmed/); expect(mockRecovery.value.pendingConfirmation).not.toBeNull();
});
test("blank, negative and non-finite rates never become a reviewed billable unit", async () => {
  await prepare(); fireEvent.change(screen.getByLabelText("Decision"), { target: { value: "reviewed" } });
  for (const value of ["", "-1", "Infinity", "NaN"]) {
    fireEvent.change(screen.getByLabelText("Agreed unit rate (USD)"), { target: { value } });
    expect(screen.getByText("Save private review")).toBeDisabled();
  }
  expect(api.post).toHaveBeenCalledTimes(2);
});
test("reject and defer are private review decisions and cannot create invoices", async () => {
  await prepare(); fireEvent.change(screen.getByLabelText("Decision"), { target: { value: "deferred" } });
  fireEvent.click(screen.getByText("Save private review")); await screen.findByText("Lesson one · deferred");
  expect(screen.getByLabelText("Select this reviewed unit for an unsent invoice draft")).toBeDisabled();
  expect(api.post.mock.calls.at(-1)[1].lines[0].disposition).toBe("deferred");
});
test("payer assignment binds exact responsibility and trainer program choices are absent", async () => {
  payerRows = [{ id: "payer", full_name: "Synthetic Payer" }, { id: "payer", full_name: "Designated Payer", payer_assignment_id: "assignment", payer_assignment_version: 3, horse_id: "horse", billing_agreement_id: "agreement" },
    { id: "trainer", full_name: "Trainer Program", billing_agreement_id: "tba_program" }];
  await open(); expect(screen.queryByRole("option", { name: /Trainer Program/ })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Adult payer"), { target: { value: "assignment" } });
  expect(screen.getByLabelText("Horse (optional)")).toBeDisabled();
  expect(mockRecovery.value.scope).toMatchObject({ owner_id: "payer", horse_id: "horse", payer_assignment_id: "assignment", payer_assignment_version: 3, billing_agreement_id: "agreement" });
});
test("partial receipt preserves completed IDs and excludes failed or completed units from selection", async () => {
  current.units.push(unit("two")); await prepare(); await review(); await review("two");
  fireEvent.click(within(screen.getByRole("region", { name: "Review Lesson two" })).getByLabelText("Select this reviewed unit for an unsent invoice draft"));
  api.post.mockImplementationOnce(async (_path, body) => {
    current = { ...current, units: [{ ...current.units[0], state: "completed", outcome: { state: "completed", invoice_id: "invoice-stable", invoice_number: "INV0001" } },
      { ...current.units[1], state: "failed", outcome: { state: "failed", reason: "current_review_required" } }] };
    return { data: { preparation: current, command: { action: "confirm", request_id: body.request_id, state: "partial", outcomes: current.units.map((u) => u.outcome) } } };
  }); selectAndConfirm(); await screen.findByText(/INV0001 \(created as an unsent draft\)/);
  expect(screen.getByText(/1 of 2 selected units have confirmed unsent invoice drafts. Review the remaining outcomes before taking further action/)).toBeInTheDocument();
  expect(screen.getAllByLabelText("Select this reviewed unit for an unsent invoice draft").every((input) => input.disabled)).toBe(true);
  expect(mockRecovery.value.pendingConfirmation).toBeNull();
  const originalConfirm = api.post.mock.calls.at(-1)[1];
  await review("two"); selectAndConfirm("two");
  await screen.findByText(/INV0002 \(created as an unsent draft\)/);
  expect(api.post.mock.calls.at(-1)[1].units).toEqual({ two: hash("e") });
  expect(api.post.mock.calls.at(-1)[1].request_id).not.toBe(originalConfirm.request_id);
  expect(screen.getByText(/INV0001 \(created as an unsent draft\)/)).toBeInTheDocument();
});
test("failed generation stays held and receipt checks never repeat preparation", async () => {
  current = prep([], { state: "preparing", generation_status: "failed" });
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one")); fireEvent.click(screen.getByText("Prepare private suggestions"));
  await screen.findByText(/original request is still unresolved/); const retained = clone(mockRecovery.value.pendingConfirmation);
  api.get.mockResolvedValueOnce({ data: { preparation: clone(current) } }); fireEvent.click(screen.getByText("Check original request receipt"));
  await waitFor(() => expect(api.get.mock.calls.at(-1)[0]).toContain("/create-receipts/"));
  expect(mockRecovery.value.pendingConfirmation).toEqual(retained); expect(api.post).toHaveBeenCalledTimes(2);
});
test("current authority refusal hides private content while preserving the submitted identity", async () => {
  await prepare(); await review(); api.post.mockRejectedValueOnce({ response: { status: 403 } }); selectAndConfirm();
  await screen.findByText(/Private invoice preparation is locked/);
  expect(screen.queryByText("Suggested lesson one")).not.toBeInTheDocument(); expect(mockRecovery.value.pendingConfirmation.action).toBe("confirm");
  expect(screen.queryByText("Check original request receipt")).not.toBeInTheDocument();
});
test("a receipt for a different payer context never clears pending", async () => {
  await context(); fireEvent.click(screen.getByLabelText("Select Lesson one"));
  api.post.mockResolvedValueOnce({ data: { preparation: prep([unit()], { scope: { ...scope, owner_id: "other-payer" } }) } });
  fireEvent.click(screen.getByText("Prepare private suggestions")); await screen.findByText(/outcome could not be confirmed/);
  expect(mockRecovery.value.pendingConfirmation.action).toBe("prepare"); expect(screen.queryByText("Suggested lesson one")).not.toBeInTheDocument();
});
test("service facts and preparation summary use authorized human payer and facility labels", async () => {
  mockUser.barn_name = "Old home label";
  mockUser.barns = [{ barn_id: "barn", role: "barn_manager", membership_status: "active", name: "Current Facility" }];
  await prepare();
  expect(screen.getByText("Payer: Synthetic Payer · Facility: Current Facility")).toBeInTheDocument();
  expect(screen.getByText(/Service period:.*Payer: Synthetic Payer · Facility: Current Facility/)).toBeInTheDocument();
  expect(screen.queryByText(/Payer: payer|Facility: barn|Old home label/)).not.toBeInTheDocument();
});
test.each([401, 403])("context %s clears already visible source evidence and prevents further actions", async (status) => {
  await context(); expect(screen.getByLabelText("Select Lesson one")).toBeInTheDocument();
  api.post.mockRejectedValueOnce({ response: { status } }); fireEvent.click(screen.getByText("Load service context"));
  await screen.findByText(/Private invoice preparation is locked/);
  expect(screen.queryByLabelText("Select Lesson one")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Adult payer")).not.toBeInTheDocument();
  expect(api.post.mock.calls.every(([path]) => path === `${ROOT}/context`)).toBe(true);
});

test("an all-failed terminal confirmation never claims a draft was created", async () => {
  await prepare(); await review();
  api.post.mockImplementationOnce(async (_path, body) => {
    const outcomes = [{ unit_id: "one", state: "failed", reason: "source_already_claimed" }];
    current = { ...current, units: [{ ...current.units[0], state: "failed", outcome: outcomes[0] }] };
    return { data: { preparation: current, command: { action: "confirm", request_id: body.request_id, state: "partial", outcomes } } };
  }); selectAndConfirm();
  await screen.findByText("No draft creation was confirmed. Review each unit’s recorded outcome below.");
  expect(screen.queryByText(/selected units have confirmed unsent invoice drafts/)).not.toBeInTheDocument();
  expect(mockRecovery.value.pendingConfirmation).toBeNull();
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/confirm"))).toHaveLength(1);
});
test("an all-completed confirmation reports only its exact selected count", async () => {
  await prepare(); await review(); selectAndConfirm();
  await screen.findByText("1 of 1 selected units have confirmed unsent invoice drafts. Review their references below.");
});


test("blank agreed rate is named and never displayed as zero or adopted from configured prices", async () => {
  current.units[0].evidence.configured_lines = [{ description: "Reference", quantity: 2, unit_amount: 75 }];
  await prepare(); const region = within(screen.getByRole("region", { name: "Review Lesson one" }));
  fireEvent.change(region.getByLabelText("Quantity"), { target: { value: "2" } });
  expect(region.getByText(/Agreed rate needs review: no price entered/)).toBeInTheDocument();
  expect(region.getByText("Line amount (USD): Needs review")).toBeInTheDocument();
  expect(region.getByLabelText("Agreed unit rate (USD)")).toHaveValue("");
});
test.each([["0", "$0.00"], ["25", "$50.00"], ["0.1", "$0.20"]])("entered rate %s has exact human quantity times rate preview", async (rate, expected) => {
  await prepare(); const region = within(screen.getByRole("region", { name: "Review Lesson one" }));
  fireEvent.change(region.getByLabelText("Quantity"), { target: { value: "2" } });
  fireEvent.change(region.getByLabelText("Agreed unit rate (USD)"), { target: { value: rate } });
  expect(region.getByText(`Line amount (USD): ${expected}`)).toBeInTheDocument();
  expect(region.queryByText(/no price entered/)).not.toBeInTheDocument();
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/confirm"))).toHaveLength(0);
});
test.each(["invalid", "-1", "0.001", "Infinity"])("invalid agreed rate %s is named and does not fabricate an amount", async (rate) => {
  await prepare(); const region = within(screen.getByRole("region", { name: "Review Lesson one" }));
  fireEvent.change(region.getByLabelText("Quantity"), { target: { value: "2" } });
  fireEvent.change(region.getByLabelText("Agreed unit rate (USD)"), { target: { value: rate } });
  expect(region.getByText(/Agreed rate needs review:/)).toBeInTheDocument();
  expect(region.getByText("Line amount (USD): Needs review")).toBeInTheDocument();
});
test("a fractional-cent line amount requires review instead of an invented rounding rule", async () => {
  await prepare(); const region = within(screen.getByRole("region", { name: "Review Lesson one" }));
  fireEvent.change(region.getByLabelText("Quantity"), { target: { value: "1.25" } });
  fireEvent.change(region.getByLabelText("Agreed unit rate (USD)"), { target: { value: "19.99" } });
  expect(region.getByText("Line amount (USD): Needs review")).toBeInTheDocument();
  expect(region.getByText(/Line amount needs review:.*fraction of a cent/)).toBeInTheDocument();
});

test("start another keeps exact raw edits before retiring the legacy writer and requires new source choice", async () => {
  await prepare();
  fireEvent.change(screen.getByLabelText("Agreed unit rate (USD)"), { target: { value: "2." } });
  fireEvent.change(screen.getByLabelText("Review note"), { target: { value: "Unfinished private decision" } });
  const prior = clone(mockRecovery.value); const destination = deferred();
  keepInvoicePreparation.mockReturnValueOnce(destination.promise);
  const posts = api.post.mock.calls.length;
  fireEvent.click(screen.getByText("Start another preparation"));
  await waitFor(() => expect(keepInvoicePreparation).toHaveBeenCalledWith(expect.objectContaining({ value: prior, userId: "issuer", barnId: "barn" })));
  expect(mockComplete).not.toHaveBeenCalled(); expect(screen.getByLabelText("Review note")).toHaveValue("Unfinished private decision");
  await act(async () => destination.resolve(true));
  await screen.findByText("Choose payer and service period");
  expect(mockComplete).toHaveBeenCalledTimes(1); expect(mockRecovery.recordId).toBe("new");
  expect(mockRecovery.value.sourceSelection).toEqual([]); expect(mockRecovery.value.preparationId).toBeNull();
  expect(screen.getByText("Prepare private suggestions")).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(posts);
});
test("failed private handoff preserves the original preparation and does not retire its writer", async () => {
  await prepare(); keepInvoicePreparation.mockRejectedValueOnce(new Error("unacknowledged"));
  fireEvent.click(screen.getByText("Start another preparation"));
  await screen.findByText(/could not be safely handed off/);
  expect(mockComplete).not.toHaveBeenCalled(); expect(mockRecovery.value.preparationId).toBe("preparation");
  expect(screen.getByRole("region", { name: "Review Lesson one" })).toBeInTheDocument();
});
test("resume opens the exact owned context and restores raw edits without restoring approval or dispatching", async () => {
  await open(); fireEvent.click(screen.getByText("Find my preparations"));
  fireEvent.click(await screen.findByText("Resume preparation 2026-10-01 through 2026-10-31"));
  await waitFor(() => expect(mockRecovery.recordId).toBe("preparation"));
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, scope, edits: { one: { id: "one", disposition: "reviewed", description: "Private raw description", quantity: "1.", unit: "lesson", unit_amount: "", rate_source_reference: "", review_note: "still unresolved", billability_confirmed: true } }, selected: ["one"] }));
  fireEvent.click(screen.getByText("Reload current preparation"));
  await screen.findByDisplayValue("Private raw description"); expect(screen.getByLabelText("Quantity")).toHaveValue("1.");
  expect(screen.getByLabelText("I reviewed this service’s billability and agreed rate.")).not.toBeChecked();
  expect(mockRecovery.value.selected).toEqual([]); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Start another preparation"));
  await screen.findByText("Choose payer and service period"); expect(keepInvoicePreparation).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test("an owned preparation without a private mirror can be explicitly reloaded from current authorized scope", async () => {
  await open(); fireEvent.click(screen.getByText("Find my preparations"));
  fireEvent.click(await screen.findByText("Resume preparation 2026-10-01 through 2026-10-31"));
  await waitFor(() => expect(mockRecovery.recordId).toBe("preparation"));
  expect(screen.getByText("Start another preparation")).toBeDisabled();
  fireEvent.click(screen.getByText("Reload current preparation")); await screen.findByRole("region", { name: "Review Lesson one" });
  expect(mockRecovery.value.scope).toEqual(scope); expect(screen.getByText("Start another preparation")).toBeEnabled(); expect(api.post).not.toHaveBeenCalled();
});
test("retained request blocks switching and preserves the original GET-only receipt identity after resume", async () => {
  await open(); fireEvent.click(screen.getByText("Find my preparations"));
  fireEvent.click(await screen.findByText("Resume preparation 2026-10-01 through 2026-10-31"));
  await waitFor(() => expect(mockRecovery.recordId).toBe("preparation"));
  const attempt = { action: "confirm", body: { request_id: "original-unknown", expected_version: hash("c"), units: { one: hash("e") }, issue_date: "2026-10-17", due_date: null, confirm_unsent_drafts: true } };
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, scope, pendingConfirmation: attempt }));
  expect(screen.getByText("Start another preparation")).toBeDisabled();
  fireEvent.click(screen.getByText("Check original request receipt")); await screen.findByText(/original receipt is unavailable/);
  expect(api.get).toHaveBeenCalledWith(`${ROOT}/preparation/commands/original-unknown`);
  expect(mockRecovery.value.pendingConfirmation).toEqual(attempt); expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test.each(["pending", "outcome_unknown"])("terminal aggregate with a %s unit still blocks switching", async (state) => {
  await prepare(); current.units[0] = { ...current.units[0], state: "conflict", outcome: { state } };
  fireEvent.click(screen.getByText("Reload current preparation")); await screen.findByText(new RegExp(`Draft outcome: ${state.replaceAll("_", " ")}`));
  expect(mockRecovery.value.pendingConfirmation).toBeNull(); expect(screen.getByText("Start another preparation")).toBeDisabled();
  expect(keepInvoicePreparation).not.toHaveBeenCalled();
});
test("late private handoff does not retire or open a workspace for a changed account", async () => {
  const view = render(<AiInvoiceDraftPanel />); fireEvent.click(await screen.findByText("Open AI draft preparation"));
  await screen.findByRole("option", { name: "Synthetic Payer" });
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, preparationId: "preparation", scope }));
  fireEvent.click(screen.getByText("Reload current preparation")); await screen.findByRole("region", { name: "Review Lesson one" });
  const destination = deferred(); keepInvoicePreparation.mockReturnValueOnce(destination.promise);
  fireEvent.click(screen.getByText("Start another preparation")); await waitFor(() => expect(keepInvoicePreparation).toHaveBeenCalledTimes(1));
  mockUser = { id: "different", barn_id: "different", role: "groom" }; view.rerender(<AiInvoiceDraftPanel />);
  await act(async () => destination.resolve(true)); expect(mockComplete).not.toHaveBeenCalled();
  expect(screen.queryByText("Choose payer and service period")).not.toBeInTheDocument();
});
test("explicit acknowledged discard from a resumed context returns to the new input context", async () => {
  await open(); fireEvent.click(screen.getByText("Find my preparations"));
  fireEvent.click(await screen.findByText("Resume preparation 2026-10-01 through 2026-10-31"));
  await waitFor(() => expect(mockRecovery.recordId).toBe("preparation"));
  act(() => mockRecovery.onDiscard());
  await waitFor(() => expect(mockRecovery.recordId).toBe("new"));
  expect(mockRecovery.value.preparationId).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});

test("terminal receipt preservation does not render an intermediate adopted draft with the old pending request", async () => {
  await prepare();
  const attempt = { action: "confirm", body: { request_id: "original-confirm", units: { one: hash("e") } } };
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, pendingConfirmation: attempt }));
  current = prep([unit("one", { state: "completed", outcome: { state: "completed", invoice_id: "invoice-one", invoice_number: "INV0001" } }), unit("new-unit")]);
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async (path) => path.endsWith("/commands/original-confirm") ? { data: { preparation: clone(current),
    command: { request_id: attempt.body.request_id, action: "confirm", state: "completed", outcomes: [current.units[0].outcome] } } } : get(path));
  const preservation = deferred(); mockPreserve.mockReturnValueOnce(preservation.promise);
  fireEvent.click(screen.getByText("Check original request receipt"));
  await waitFor(() => expect(mockPreserve.mock.calls.at(-1)[0].pendingConfirmation).toBeNull());
  // Until the exact terminal value is retained, React must not expose a new
  // autosave value that reintroduces the old pending command behind that write.
  expect(mockRecovery.value.edits["new-unit"]).toBeUndefined();
  expect(mockRecovery.value.pendingConfirmation).toEqual(attempt);
  await act(async () => preservation.resolve(true));
  await waitFor(() => expect(mockRecovery.value.pendingConfirmation).toBeNull());
  expect(mockRecovery.value.edits["new-unit"]).toBeDefined();
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/confirm"))).toHaveLength(0);
});

test("a terminal receipt whose private preservation fails keeps the original request held", async () => {
  await prepare();
  const attempt = { action: "confirm", body: { request_id: "original-confirm", units: { one: hash("e") } } };
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, pendingConfirmation: attempt }));
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async (path) => path.endsWith("/commands/original-confirm") ? { data: { preparation: clone(current),
    command: { request_id: attempt.body.request_id, action: "confirm", state: "completed", outcomes: [] } } } : get(path));
  mockPreserve.mockRejectedValueOnce(new Error("Private storage failed"));
  fireEvent.click(screen.getByText("Check original request receipt"));
  await screen.findByText(/original receipt is unavailable or unresolved/);
  expect(mockRecovery.value.pendingConfirmation).toEqual(attempt);
  expect(screen.getByText("Start another preparation")).toBeDisabled();
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/confirm"))).toHaveLength(0);
});
