// FF-14-R010 (c): on Trainer Agreements, the payer sees the lessons their agreement was used on, under the version in
// force. Rendered through the real page.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TrainerBillingAgreements from "../pages/TrainerBillingAgreements";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "payer", barn_id: "barn", role: "parent", minor_status: "adult" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: jest.fn(), complete: jest.fn() }) }));

const version = (number, extra = {}) => ({ version: number, status: "accepted", payer_user_id: "payer", beneficiary: { kind: "rider", id: "rider" },
  beneficiary_name: "Alex Rider", source_reference: "winter-001", source_version: "1", price_cents: 30000, currency: "USD", cadence: "monthly",
  allowance_count: 2, allowance_unit: "private lessons", allowance_period: "weekly", effective_from: "2026-01-01", reviewed_terms: `Terms ${number}`, ...extra });
const agreement = (extra = {}) => ({ id: "a1", program_id: "p1", program_name: "Winter program", status: "active", revision: 1, versions: [version(1), version(2)], ...extra });
const USE = { kind: "lesson", returned: false, quarters: 4, version: 2, can_ask: true, lesson: { id: "l1", start_time: "2026-03-02T16:00:00+00:00", trainer_name: "Pat Trainer" } };
const uses = (allowance = {}) => ({ agreement_id: "a1", version: 2, barn_timezone: "America/Chicago", allowance: { id: "contract:a1",
  kind: "contract_allowance", label: "Winter program", count: 2, unit: "private lessons", period: "weekly", uses: [USE],
  current_period: { start: "2026-03-02", end: "2026-03-08", zone: "America/Chicago", total_quarters: 8, used_quarters: 4, remaining_quarters: 4 }, ...allowance } });
const USES = "/billing/trainer-bindings/agreements/a1/uses";
let answer;
const reads = () => api.get.mock.calls.filter(([path]) => path.endsWith("/uses"));
const show = async (row = agreement()) => {
  api.get.mockImplementation(async (path) => path === "/billing/trainer-bindings" ? { data: { programs: [], agreements: [row], payers: [], beneficiaries: [] } } : answer(path));
  render(<MemoryRouter initialEntries={["/billing/trainer-agreements"]}><TrainerBillingAgreements /></MemoryRouter>);
  await screen.findByText("Terms 1");
};

beforeEach(() => { jest.clearAllMocks(); answer = async () => ({ data: uses() }); });

test("the payer sees the count and each lesson under the version in force only", async () => {
  await show();
  const shown = await screen.findByTestId("agreement-uses-a1");
  expect(shown).toHaveTextContent("1 used · 1 remaining of 2 private lessons");
  expect(shown).toHaveTextContent("2026-03-02 through 2026-03-08 (America/Chicago)");
  expect(shown).toHaveTextContent("Lesson · Trainer: Pat Trainer · Counts as 1 of the allowance's private lessons · Agreement version 2");
  expect(shown.parentElement).toHaveTextContent("Version 2: accepted");
  expect(shown.parentElement).not.toHaveTextContent("Version 1: accepted");
  expect(reads()).toEqual([[USES, expect.objectContaining({ _expectedUser: "payer" })]]);
  expect(screen.queryByRole("link", { name: "Open Agreement" })).toBeNull();  // they are on that page
});

test("a version that isn't on this page gets no uses", async () => {
  await show(agreement({ versions: [version(1)] }));
  await waitFor(() => expect(reads()).toHaveLength(1));
  expect(screen.queryByText("Uses")).toBeNull();
});

test("without a count for the period, My Lessons' own line shows and no list", async () => {
  answer = async () => ({ data: uses({ current_period: undefined, uses: undefined }) });
  await show();
  expect(await screen.findByText("This is the included contract allowance. A remaining balance is not calculated here.")).toBeVisible();
  expect(screen.queryByText("Uses")).toBeNull();
});

test("refused (404), nothing shows; a failed read says so and the terms stay", async () => {
  answer = async () => { throw Object.assign(new Error("404"), { response: { status: 404 } }); };
  await show();
  await waitFor(() => expect(reads()).toHaveLength(1));
  expect(screen.queryByText("Uses")).toBeNull();
  answer = async () => { throw new Error("offline"); };
  fireEvent.click(screen.getByRole("button", { name: "Reload agreements" }));
  expect(await screen.findByText("The list of uses couldn't be loaded. Reload agreements to try again.")).toBeVisible();
  expect(screen.queryByText(/The count above is unchanged/)).toBeNull();  // no count is shown to be unchanged
  expect(screen.getByText("Terms 2")).toBeVisible();
});

test("a count that came without its list keeps the count and says the list is missing", async () => {
  answer = async () => ({ data: uses({ uses: null }) });
  await show();
  const shown = await screen.findByTestId("agreement-uses-a1");
  expect(shown).toHaveTextContent("1 used · 1 remaining of 2 private lessons");
  expect(shown).toHaveTextContent("The list of uses couldn't be loaded. The count above is unchanged.");
});

test.each([
  ["another payer", { versions: [version(1, { payer_user_id: "someone" })] }],
  ["a proposal", { versions: [version(1, { status: "pending" })] }],
  ["an ended agreement", { status: "revoked" }],
  ["a horse", { versions: [version(1, { beneficiary: { kind: "horse", id: "h" } })] }],
  ["no allowance", { versions: [version(1, { allowance_count: 0, allowance_period: "not_included" })] }],
])("nothing is asked of the server for %s", async (_name, extra) => {
  await show(agreement(extra));
  expect(reads()).toEqual([]);
});

test("Ask Trainer shows where the server offers it and sends the use it is beside", async () => {
  answer = async () => ({ data: uses({ uses: [USE, { ...USE, can_ask: undefined, question: "answered", lesson: { ...USE.lesson, id: "l2" } }] }) });
  api.post.mockResolvedValue({ data: { id: "q1" } });
  await show();
  expect(within(await screen.findByTestId("lesson-question-l2")).queryByRole("button")).toBeNull();
  expect(screen.getByTestId("lesson-question-l2")).toHaveTextContent("Answered");
  fireEvent.click(within(screen.getByTestId("lesson-question-l1")).getByRole("button", { name: "Ask Trainer" }));
  fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Was this the long one?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send Question" }));
  expect(await screen.findByText("Question open")).toBeVisible();
  const [path, body, config] = api.post.mock.calls[0];
  expect([path, body.allowance_id, body.lesson_id, body.body]).toEqual(["/my-lessons/questions", "contract:a1", "l1", "Was this the long one?"]);
  expect(config).toEqual(expect.objectContaining({ _expectedUser: "payer" }));
});
