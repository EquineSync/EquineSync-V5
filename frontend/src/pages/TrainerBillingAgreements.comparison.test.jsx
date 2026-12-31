import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TrainerBillingAgreements from "./TrainerBillingAgreements";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true }) }));
jest.mock("../lib/guardianAccessNotice", () => ({ readGuardianAccessNotice: async () => false }));
const page = () => <MemoryRouter><TrainerBillingAgreements /></MemoryRouter>;
const table = { name: "Agreement changes" };
function fixture(renewal = false) {
  const current = { version: 1, payer_user_id: "payer", status: "accepted", price_cents: 12000, currency: "USD",
    cadence: "monthly", allowance_count: 4, allowance_unit: "lessons", allowance_period: "monthly",
    effective_from: "2026-12-01", effective_through: "2026-12-31", pricing_disclosure: { quote: { buyer_price_cents: 12345 } } };
  const proposed = { ...current, version: 2, status: "pending", effective_from: "2027-01-01", effective_through: null,
    ...(!renewal && { price_cents: 16000, allowance_count: 6, pricing_disclosure: { quote: { buyer_price_cents: 16789 } } }) };
  const side = v => ({ version: v.version, effective_from: v.effective_from, effective_through: v.effective_through,
    terms: { price_cents: v.price_cents, currency: v.currency, cadence: v.cadence, allowance_count: v.allowance_count,
      allowance_unit: v.allowance_unit, allowance_period: v.allowance_period, proration_method: "by_day" }, pricing_disclosure: v.pricing_disclosure });
  return { id: "agreement", status: "active", program_name: "Winter", versions: [current, proposed],
    amendment_comparison: { current: side(current), proposed: side(proposed), changed_terms: renewal ? {} : {
      price_cents: { from: 12000, to: 16000 }, allowance_count: { from: 4, to: 6 } } } };
}
const response = row => ({ data: { agreements: row ? [row] : [], programs: [], can_review: false } });
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "payer", barn_id: "barn", role: "rider", minor_status: "adult" };
});

test.each([false, true])("pending comparison shows exact versions, dates and saved amounts, renewal=%s", async renewal => {
  api.get.mockResolvedValue(response(fixture(renewal)));
  render(page());
  const review = within(await screen.findByRole("table", table));
  expect(review.getByRole("columnheader", { name: "Current version 1" })).toBeVisible();
  expect(review.getByRole("columnheader", { name: "Proposed version 2" })).toBeVisible();
  expect(review.getByRole("row", { name: /Effective dates/ })).toHaveTextContent(/2026-12-01 through 2026-12-31.*2027-01-01 onward/);
  expect(review.getByRole("row", { name: /Service amount/ })).toHaveTextContent(renewal ? /120\.00 USD.*120\.00 USD/ : /120\.00 USD.*160\.00 USD/);
  expect(review.getByRole("row", { name: /Included allowance count/ })).toHaveTextContent(renewal ? /4.*4/ : /4.*6/);
  expect(review.getByRole("row", { name: /Regular payment price/ })).toHaveTextContent(renewal ? /123\.45.*123\.45/ : /123\.45.*167\.89/);
  expect(Boolean(screen.queryByText("The compared terms are unchanged."))).toBe(renewal);
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["missing", "stale", "former payer"])("withholds %s comparison on the existing payer page", async reason => {
  const row = fixture();
  if (reason === "missing") delete row.amendment_comparison;
  if (reason === "stale") row.amendment_comparison.proposed.version = 3;
  if (reason === "former payer") row.versions.shift();
  api.get.mockResolvedValue(response(row));
  render(page());
  await screen.findByText("Winter · active");
  expect(screen.queryByRole("table", table)).toBeNull();
  if (reason === "former payer") expect(screen.queryByText(/123\.45/)).toBeNull();
});

test("changing payers clears the visible comparison before the new read resolves", async () => {
  api.get.mockResolvedValueOnce(response(fixture()));
  const view = render(page());
  await screen.findByRole("table", table);
  let finish;
  api.get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  mockUser = { ...mockUser, id: "second-payer" };
  view.rerender(page());
  expect(screen.queryByText(/123\.45/)).toBeNull();
  await act(async () => finish(response(null)));
  expect(screen.queryByRole("table", table)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

function bookingReview(count) {
  const row = fixture();
  if (count !== undefined) row.amendment_comparison.booked_lesson_count = count;
  return response(row);
}

test("a payer sees one booked lesson, then zero, then only the terms after losing lesson access", async () => {
  api.get.mockResolvedValueOnce(bookingReview(1)).mockResolvedValueOnce(bookingReview(0))
    .mockResolvedValueOnce(bookingReview());
  render(page());
  expect(await screen.findByText("1 booked lesson within the proposed dates.")).toBeVisible();

  const reload = () => fireEvent.click(screen.getByRole("button", { name: "Reload agreements" }));
  reload();
  expect(await screen.findByText("0 booked lessons within the proposed dates.")).toBeVisible();
  expect(screen.queryByText("1 booked lesson within the proposed dates.")).toBeNull();

  reload();
  const review = within(await screen.findByRole("table", table));
  expect(review.getByRole("columnheader", { name: "Current version 1" })).toBeVisible();
  expect(review.getByRole("columnheader", { name: "Proposed version 2" })).toBeVisible();
  expect(screen.queryByText(/booked lessons? within the proposed dates/i)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("switching payers hides the previous booked lesson count while the new workspace loads", async () => {
  let finish;
  api.get.mockResolvedValueOnce(bookingReview(1))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page());
  await screen.findByText("1 booked lesson within the proposed dates.");
  mockUser = { ...mockUser, id: "second-payer" };
  view.rerender(page());
  expect(screen.queryByText(/booked lessons? within the proposed dates/i)).toBeNull();
  expect(screen.queryByRole("table", table)).toBeNull();
  await act(async () => finish(response(null)));
  expect(await screen.findByText("No agreements are available in this context.")).toBeVisible();
  expect(screen.queryByText(/booked lessons? within the proposed dates/i)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
