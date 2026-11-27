import * as helper from "./readFailure";
import { readFailure } from "./readFailure";

// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// readFailure is what every read's catch asks: a 401 is "signedOut", on purpose, never a failed read.
test.each([[{ response: { status: 401 } }, "signedOut"], [{ response: { status: 403 } }, "refused"], [{ response: { status: 404 } }, "refused"],
  [{ response: { status: 500 } }, "failed"], [new Error("Network Error"), "failed"], [undefined, "failed"]])(
  "readFailure: %j is %s", (err, kind) => expect(readFailure(err)).toBe(kind));

// The old two-kind name (failureKind, where a 401 was a failed read) went when its last caller, pages/Health.jsx, moved
// to readFailure: a read that asked it would say an ended sign-in as "could not be loaded".
test("the helper has one answer under one name: no second meaning for a 401 is left to import", () => {
  expect(Object.keys(helper)).toEqual(["readFailure"]);
});
