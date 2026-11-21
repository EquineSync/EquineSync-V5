import { failureKind } from "./readFailure";

test.each([[{ response: { status: 403 } }, "refused"], [{ response: { status: 404 } }, "refused"],
  [{ response: { status: 500 } }, "failed"], [{ response: { status: 401 } }, "failed"], [new Error("Network Error"), "failed"],
  [undefined, "failed"]])("%j is %s", (err, kind) => expect(failureKind(err)).toBe(kind));
