import { describeTerms, expiryToSend, purchaseExpiry, shownInstant } from "./packageExpiry";

test("with no zone a screen keeps its own format, so trainer screens do not change", () => {
  const at = new Date("2026-11-09T17:00:00Z");
  expect(shownInstant(at)).toBe(at.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }));
});

test.each([[true, /^Expired Jan 1, 2099, 12:00\sPM ET\./], [false, /start before Jan 1, 2099, 12:00\sPM ET\.$/]])(
  "given a zone, an expiry reads on the barn's clock with the zone named (expired: %s)", (expired, words) => {
    expect(purchaseExpiry({ expires_at: "2099-01-01T17:00:00+00:00", expired }, undefined, "America/New_York").text).toMatch(words);
  });

const terms = (extra = {}) => ({ expires: true, expires_after_days: 90, at_expiry: "forfeit", refund_form: null, terms_version: 1, ...extra });
const now = new Date("2026-11-01T12:00:00Z");

test("the terms in words: never, forfeit, account credit, cash, and values the API does not send", () => {
  expect(describeTerms(null)).toBeNull();
  expect(describeTerms({ expires: false })).toBeNull();
  expect(describeTerms(terms())).toBe("Credits expire 90 days after they are issued. Unused credits are then forfeit.");
  expect(describeTerms(terms({ expires_after_days: 1 }))).toMatch(/^Credits expire 1 day after/);
  expect(describeTerms(terms({ at_expiry: "refund", refund_form: "account_credit" }))).toBe("Credits expire 90 days after they are issued. Unused credits are then refunded as account credit, once the trainer confirms.");
  expect(describeTerms(terms({ at_expiry: "refund", refund_form: "cash" }))).toMatch(/refunded as cash, once the trainer confirms\.$/);
  expect(describeTerms(terms({ expires_after_days: "90" }))).toBe("Credits expire. Unused credits are then forfeit.");
  expect(describeTerms(terms({ at_expiry: "donate" }))).toBe("Credits expire 90 days after they are issued.");  // never guessed as forfeit
});

test("a purchase's expiry, with the exact date and time shown", () => {
  expect(purchaseExpiry({ id: "p" }, now)).toBeNull();
  expect(purchaseExpiry({ credit_expiry: { expires: false } }, now)).toBeNull();
  const soon = "2026-12-01T12:00:00+00:00", gone = "2026-10-01T12:00:00+00:00";
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), activated_at: "x", credit_expires_at: soon }, now))
    .toEqual({ expired: false, text: `These credits cover lessons that start before ${shownInstant(new Date(soon))}.` });
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), activated_at: "x", credit_expires_at: gone }, now))
    .toEqual({ expired: true, text: `Expired ${shownInstant(new Date(gone))}. These credits cover only lessons that started before then.` });
});

test("a payment still settling shows the terms, not a fault; closed checkouts show nothing", () => {
  expect(purchaseExpiry({ status: "pending", credit_expiry: terms() }, now)).toEqual({ expired: false, text: describeTerms(terms()) });
  for (const status of ["void", "failed", "refunded"]) expect(purchaseExpiry({ status, credit_expiry: terms() }, now)).toBeNull();
});

test("anything the server could not read needs review", () => {
  const review = { expired: true, review: true, text: expect.stringMatching(/needs review/) };
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), credit_expiry_unreadable: true }, now)).toEqual(review);
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), activated_at: "2026-10-01T00:00:00Z" }, now)).toEqual(review);  // issued, no date
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), credit_expires_at: "2026-12-01T12:00:00" }, now)).toEqual(review);  // no time zone
  expect(purchaseExpiry({ status: "active", credit_expiry: terms(), credit_expires_at: "soon+00:00" }, now)).toEqual(review);
  // A My lessons allowance row: expires_at plus the server's expired flag.
  expect(purchaseExpiry({ expires_at: null, expired: true }, now)).toEqual(review);
  expect(purchaseExpiry({ expires_at: "2026-12-01T12:00:00+00:00", expired: true }, now).expired).toBe(true);  // the server decides
  expect(purchaseExpiry({ expires_at: null, expired: false }, now)).toBeNull();
});

test("what the form sends: nothing unticked, terms when ticked, and a refusal when expiry is not offered", () => {
  const options = { available: true, max_days: 365, refund_forms: ["account_credit", "cash"] };
  const form = { expires: true, expires_after_days: "90", at_expiry: "forfeit", refund_form: "" };
  expect(expiryToSend({ ...form, expires: false }, options)).toBeNull();
  expect(expiryToSend({ ...form, expires: false }, null)).toBeNull();
  expect(expiryToSend(form, options)).toEqual({ terms: { expires: true, expires_after_days: 90, at_expiry: "forfeit", refund_form: null } });
  expect(expiryToSend(form, null).error).toMatch(/not available right now/);  // a restored draft never publishes as never-expiring
  expect(expiryToSend({ ...form, expires_after_days: "366" }, options).error).toMatch(/1 to 365 days/);  // the API's limit
  expect(expiryToSend({ ...form, at_expiry: "refund" }, options).error).toMatch(/account credit or cash/);
  expect(expiryToSend({ ...form, at_expiry: "refund", refund_form: "cash" }, { ...options, refund_forms: ["account_credit"] }).error).toMatch(/account credit or cash/);
});
