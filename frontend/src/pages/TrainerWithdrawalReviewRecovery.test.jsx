import React from "react";
import {act, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {MemoryRouter, Route, Routes} from "react-router-dom";
import TrainerBillingAgreements from "./TrainerBillingAgreements";
import MyBills from "./MyBills";
import {api} from "../lib/api";

jest.mock("../lib/api", () => ({...jest.requireActual("../lib/api"), api: {get: jest.fn(), post: jest.fn()}}));
let mockUser;
jest.mock("../context/AuthContext", () => ({useAuth: () => ({user: mockUser})}));
jest.mock("../components/TrainerFinancialOperations", () => () => null);
jest.mock("../hooks/useProtectedDraft", () => ({__esModule: true, default: () => ({
  status: "ready", ready: true, preserve: async () => true, complete: async () => true,
})}));

const root = "/billing/trainer-bindings";
const page = () => <MemoryRouter><TrainerBillingAgreements /></MemoryRouter>;
function agreement(id) {
  const version = {reviewed_by: "trainer", payer_user_id: "payer", beneficiary_name: "Synthetic rider",
    source_reference: id, currency: "USD", cadence: "monthly", allowance_unit: "lessons", allowance_period: "monthly",
    effective_through: null, pricing_disclosure: {hash: "quote", quote: {buyer_price_cents: 12840}}};
  return {id, revision: 3, program_id: id, program_name: id, status: "active", current_version: 1,
    can_withdraw_proposal: true, versions: [
      {...version, version: 1, source_version: "1", status: "accepted", pricing_disclosure: {hash: "original-quote", quote: {buyer_price_cents: 10700}}, price_cents: 10000, allowance_count: 3,
        reviewed_terms: `${id} original private terms.`, effective_from: "2031-03-01"},
      {...version, version: 2, source_version: "2", status: "pending", price_cents: 12000, allowance_count: 4,
        reviewed_terms: `${id} proposed private terms.`, effective_from: "2031-05-01"},
    ]};
}
function workspace(agreements) {
  return {agreements, programs: [], payers: [], beneficiaries: [], can_operate: false, can_review: mockUser.role === "trainer"};
}
beforeEach(() => {
  jest.resetAllMocks();
  mockUser = {id: "trainer", barn_id: "barn", role: "trainer", minor_status: "adult"};
});
const other = agreement("Independent agreement");
function article(id) {
  return screen.getByRole("heading", {name: `${id} · active`}).closest("article");
}
function lostResponse(status, freshRows) {
  const chosen = agreement("Affected agreement");
  let key;
  let checked = false;
  api.get.mockImplementation(async (url) => {
    if (url === root) return {data: workspace(checked ? freshRows : [chosen, other])};
    if (key && url === `${root}/receipts/${key}`) {
      checked = true;
      throw {response: {status, data: {detail: "Agreement unavailable"}}};
    }
    throw new Error("Unexpected read");
  });
  api.post.mockImplementation(async (_url, command) => {
    key = command.request_id;
    throw new Error("Synthetic lost acknowledgement");
  });
  return {checked: () => checked};
}
async function submitOnce() {
  await screen.findByText("Affected agreement proposed private terms.");
  const row = within(article("Affected agreement"));
  fireEvent.click(row.getByRole("button", {name: /^withdraw proposal$/i}));
  fireEvent.click(row.getByRole("button", {name: /confirm withdrawal/i}));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
}
async function checkOriginal(scenario) {
  if (!scenario.checked()) {
    fireEvent.click(await screen.findByRole("button", {name: /check saved withdrawal/i}));
  }
  await waitFor(() => expect(scenario.checked()).toBe(true));
}

test.each(["switch off", "agreement revoked"])("%s after an interrupted withdrawal cannot establish no saved decision", async (loss) => {
  const fresh = agreement("Affected agreement");
  delete fresh.can_withdraw_proposal;
  delete fresh.current_version;
  fresh.versions[1].status = "withdrawn";
  if (loss === "agreement revoked") {
    fresh.status = "revoked";
    fresh.versions = [];
  }
  const scenario = lostResponse(404, [fresh]);
  render(page());
  await submitOnce();
  await checkOriginal(scenario);
  await act(async () => {});
  expect(document.body).not.toHaveTextContent(/no saved withdrawal|nothing was recorded|withdrawal was not recorded/i);
  const messages = [...screen.queryAllByRole("alert"), ...screen.queryAllByRole("status")].map((el) => el.textContent);
  expect(messages.join(" ")).toMatch(/unconfirmed|unknown|unavailable|cannot confirm|could not (confirm|verify)|unable to (confirm|verify)/i);
  expect(screen.queryByRole("button", {name: /confirm withdrawal/i})).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a restricted receipt refreshes the authorized terms without leaking the earlier proposal", async () => {
  const allowed = agreement("Affected agreement");
  allowed.versions = [allowed.versions[0]];
  delete allowed.can_withdraw_proposal;
  delete allowed.current_version;
  const scenario = lostResponse(409, [allowed, other]);
  render(page());
  await submitOnce();
  await checkOriginal(scenario);
  await waitFor(() => expect(screen.queryByText("Affected agreement proposed private terms.")).toBeNull());
  expect(await screen.findByText("Affected agreement original private terms.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a restricted saved command leaves a separate eligible agreement actionable after reload", async () => {
  const scenario = lostResponse(409, [other]);
  render(page());
  await submitOnce();
  await checkOriginal(scenario);
  fireEvent.click(screen.getByRole("button", {name: "Reload agreements"}));
  await waitFor(() => expect(screen.queryByText("Affected agreement proposed private terms.")).toBeNull());
  const row = within(article(other.id));
  const independent = row.queryByRole("button", {name: /^withdraw proposal$/i});
  expect(independent).not.toBeNull();
  expect(independent).toBeEnabled();
  fireEvent.click(independent);
  expect(row.getByRole("button", {name: /confirm withdrawal/i})).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("reopening reads the settled decision without resubmitting a lost withdrawal", async () => {
  lostResponse(409, []);
  const initial = render(page());
  await submitOnce();
  initial.unmount();
  const settled = agreement("Affected agreement");
  settled.versions[1].status = "withdrawn";
  delete settled.can_withdraw_proposal;
  api.get.mockResolvedValue({data: workspace([settled])});
  render(page());
  await screen.findByText("Affected agreement proposed private terms.");
  expect(article(settled.id)).toHaveTextContent(/Version 2: withdrawn/i);
  expect(screen.queryByRole("button", {name: /confirm withdrawal/i})).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the replacement payer follows My Bills to their withdrawn proposal without seeing the old payer terms", async () => {
  mockUser = {id: "replacement", barn_id: "barn", role: "parent", minor_status: "adult"};
  const row = agreement("Family agreement");
  row.versions = [{...row.versions[1], status: "withdrawn", payer_user_id: mockUser.id}];
  delete row.can_withdraw_proposal;
  delete row.current_version;
  api.get.mockImplementation(async (url) => {
    if (url === "/billing/capabilities") return {data: {my_bills: true, trainer_agreements: true, trainer_invoices: true}};
    if (url === "/billing/age-eligibility") return {data: {eligible: true, can_confirm: false, status: "eligible",
      evidence_method: "established_adult", policy_id: "synthetic-age-policy"}};
    if (url === root) return {data: workspace([row])};
    return {data: []};
  });
  render(<MemoryRouter initialEntries={["/my-bills"]}><Routes>
    <Route path="/my-bills" element={<MyBills />} />
    <Route path="/billing/trainer-agreements" element={<TrainerBillingAgreements />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("link", {name: "Trainer agreements"}));
  await screen.findByText("Family agreement proposed private terms.");
  expect(article(row.id)).toHaveTextContent(/Version 2: withdrawn/i);
  expect(screen.queryByText("Family agreement original private terms.")).toBeNull();
  expect(screen.queryByRole("button", {name: /accept responsibility|withdraw proposal/i})).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a withheld comparison does not label the visible older terms as current or offer confirmation", async () => {
  const row = agreement("Scoped terms");
  delete row.current_version;
  delete row.can_withdraw_proposal;
  row.versions[1].version = 3;
  row.versions[1].source_version = "3";
  api.get.mockResolvedValue({data: workspace([row])});
  render(page());
  await screen.findByText("Scoped terms proposed private terms.");
  const terms = within(article(row.id));
  expect(terms.getByText("Scoped terms original private terms.")).toBeInTheDocument();
  expect(terms.queryByText(/terms in effect today|no accepted version is in effect today/i)).toBeNull();
  expect(terms.queryByRole("button", {name: /withdraw proposal|confirm withdrawal/i})).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
