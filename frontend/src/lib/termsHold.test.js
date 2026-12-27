// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): what the web app knows about the hold. The server's words are matched
// exactly (backend/tests/test_terms_hold.py reads this file's copy), and the pages a held person may still open are
// whole paths, never a fragment of another.
import { TERMS_HOLD_PATHS, TERMS_HOLD_REFUSAL, allowedWhileTermsHeld, isTermsHoldRefusal } from "./termsHold";

test("a held person may still open the agreement and their data, and nothing else", () => {
  expect(TERMS_HOLD_PATHS).toEqual(["/agree", "/settings/your-data"]);
  for (const path of ["/agree", "/agree/", "/settings/your-data", "/settings/your-data/"]) {
    expect(allowedWhileTermsHeld(path)).toBe(true);
  }
  for (const path of [undefined, null, "", "/", "/agreements", "/settings", "/settings/your-data-x", "/dashboard",
    "/dashboard/agree", "/x/settings/your-data"]) {
    expect(allowedWhileTermsHeld(path)).toBe(false);
  }
});

test("only a 403 carrying the hold's exact words is the hold", () => {
  const refusal = (status, detail) => ({ response: { status, data: { detail } } });
  expect(TERMS_HOLD_REFUSAL).toContain("on the web");
  expect(isTermsHoldRefusal(refusal(403, TERMS_HOLD_REFUSAL))).toBe(true);
  expect(isTermsHoldRefusal(refusal(401, TERMS_HOLD_REFUSAL))).toBe(false);
  expect(isTermsHoldRefusal(refusal(403, "Insufficient role"))).toBe(false);
  expect(isTermsHoldRefusal(refusal(403, { message: TERMS_HOLD_REFUSAL }))).toBe(false);
  expect(isTermsHoldRefusal(new Error("network"))).toBe(false);
  expect(isTermsHoldRefusal(undefined)).toBe(false);
});
