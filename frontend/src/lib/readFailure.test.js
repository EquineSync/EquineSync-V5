import { failureKind, readFailure } from "./readFailure";

// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// readFailure is what every read's catch asks: a 401 is "signedOut", on purpose, never a failed read.
test.each([[{ response: { status: 401 } }, "signedOut"], [{ response: { status: 403 } }, "refused"], [{ response: { status: 404 } }, "refused"],
  [{ response: { status: 500 } }, "failed"], [new Error("Network Error"), "failed"], [undefined, "failed"]])(
  "readFailure: %j is %s", (err, kind) => expect(readFailure(err)).toBe(kind));

// failureKind is kept only for pages/Health.jsx, which is not changed yet: there a 401 is still a failed read, as on main.
test.each([[{ response: { status: 403 } }, "refused"], [{ response: { status: 404 } }, "refused"],
  [{ response: { status: 500 } }, "failed"], [{ response: { status: 401 } }, "failed"], [new Error("Network Error"), "failed"],
  [undefined, "failed"]])("failureKind (Health.jsx only, until its own change): %j is %s", (err, kind) => expect(failureKind(err)).toBe(kind));
