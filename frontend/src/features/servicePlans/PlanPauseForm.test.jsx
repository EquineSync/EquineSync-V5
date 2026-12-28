// FF-46-R006 Q10 (approved 28 Dec 2026): a pause's reduced charge is lower than the plan's price on its start date,
// as core/provider_service_plans._price_on reads it: the version in force that day, its continuation's price once past
// the term's end as agreed pauses moved it, else its term price. The server refuses the same (422), and again on accept.
import { EMPTY_PAUSE, pauseProblem } from "./PlanPauseForm";
import { cents, priceOn } from "../../lib/servicePlans";

const TERMS = { service: "Trim and balance", category: "farrier", price_cents: 9000, cadence: "every_6_weeks" };
const version = (over) => ({ number: 1, status: "accepted", effective_from: "2027-01-01", ends_on: null, continuation: null,
  continuation_terms: null, terms: TERMS, ...over });
const plan = (versions, pauses = []) => ({ id: "plan-1", versions, pauses, status: { on: "2027-01-01" } });
const form = (starts_on, reduced_price, over = {}) => ({
  ...EMPTY_PAUSE, starts_on, expected_return_on: "2027-06-30", charges: "reduced", reduced_price, ...over,
});
const lower = (price) => `The reduced charge must be lower than ${cents(price)}, the plan's price when the pause starts.`;
const TODAY = "2027-01-01";

test("a reduced charge as high as the price, or higher, is refused, and one cent lower passes", () => {
  const p = plan([version()]);
  expect(pauseProblem(form("2027-01-20", "90"), TODAY, p)).toBe(lower(9000));
  expect(pauseProblem(form("2027-01-20", "90.01"), TODAY, p)).toBe(lower(9000));
  expect(pauseProblem(form("2027-01-20", "89.99"), TODAY, p)).toBeNull();
});

test("the price is the one in force on the start date, not today's", () => {
  const p = plan([version(), version({ number: 2, effective_from: "2027-01-31", terms: { ...TERMS, price_cents: 9900 } })]);
  expect(pauseProblem(form("2027-01-10", "95"), TODAY, p)).toBe(lower(9000));
  expect(pauseProblem(form("2027-02-05", "95"), TODAY, p)).toBeNull();
  expect(priceOn(p, "2027-01-30")).toBe(9000);
  expect(priceOn(p, "2027-01-31")).toBe(9900);
});

test("in a month-to-month continuation the continuation's price is the one", () => {
  const p = plan([version({ ends_on: "2027-01-31", continuation: "month_to_month", continuation_terms: { price_cents: 7000, notice_days: 30 } })]);
  expect(pauseProblem(form("2027-02-10", "80"), TODAY, p)).toBe(lower(7000));
  expect(pauseProblem(form("2027-02-10", "69.99"), TODAY, p)).toBeNull();
  expect(priceOn(p, "2027-01-31")).toBe(9000);
});

test("days an agreed pause added to the term move when the continuation's price starts", () => {
  const added = { id: "pause-a", status: "returned", version: 1, starts_on: "2027-01-05", end_date_effect_days: 10 };
  const p = plan([version({ ends_on: "2027-01-31", continuation: "month_to_month", continuation_terms: { price_cents: 7000, notice_days: 30 } })], [added]);
  expect(priceOn(p, "2027-02-10")).toBe(9000);
  expect(priceOn(p, "2027-02-11")).toBe(7000);
  expect(pauseProblem(form("2027-02-10", "80"), TODAY, p)).toBeNull();
  expect(pauseProblem(form("2027-02-11", "80"), TODAY, p)).toBe(lower(7000));
  const declined = { ...added, status: "declined" };   // only an agreed pause moves the end
  expect(priceOn(plan(p.versions, [declined]), "2027-02-10")).toBe(7000);
  const accepted = { ...added, status: "accepted" };   // agreed and not yet returned moves it too
  expect(priceOn(plan(p.versions, [accepted]), "2027-02-10")).toBe(9000);
  const otherVersion = { ...added, version: 2 };   // days added to another version's term leave this one's end alone
  expect(priceOn(plan(p.versions, [otherVersion]), "2027-02-10")).toBe(7000);
});

test("only a reduced charge is checked, and with nothing in force on the start date the server decides", () => {
  const p = plan([version({ effective_from: "2027-03-01" })]);
  expect(priceOn(p, "2027-01-20")).toBeNull();
  expect(pauseProblem(form("2027-01-20", "95"), TODAY, p)).toBeNull();
  expect(pauseProblem(form("2027-03-05", "95", { charges: "continue" }), TODAY, p)).toBeNull();
  expect(pauseProblem(form("2027-03-05", "95"), TODAY, p)).toBe(lower(9000));
});
