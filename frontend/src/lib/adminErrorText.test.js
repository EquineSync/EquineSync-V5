import {
  AUDIT_UNAVAILABLE, EXPORT_NOT_MADE, EXPORT_WORDS, READ_NOT_SHOWN, READ_WORDS, RECEIPT_NOT_RETURNED,
  adminErrorText, adminReadError, detailText, isAuditUnavailable,
} from "./adminErrorText";

// The refusal in the shape core/audit.py sends it (code, message, action, action_id); the message is the server's own.
// The action name stands for a read's access row; the id is a uuid hex, as the server's is when it has one.
const auditRefusal = {
  code: "audit_unavailable",
  message: "The audit store did not confirm this action's record, so it was not performed. Nothing was disclosed, charged or sent. Try again once audit is healthy.",
  action: "admin.read.access",
  action_id: "0123456789abcdef0123456789abcdef",
};
const failure = (detail, status = 503) => ({
  message: `Request failed with status code ${status}`, response: { status, data: { detail } },
});

test("a string detail is the line", () => {
  expect(detailText("Admin role required.", "Fallback.")).toBe("Admin role required.");
  expect(adminReadError(failure("Admin role required.", 403), "Fallback.")).toBe("Admin role required.");
});

test("an object detail gives its message, never the object", () => {
  const line = adminErrorText(failure({ code: "step_up_required", message: "Enter your code." }, 401), "Fallback.");
  expect(line).toBe("Enter your code.");
  expect(typeof adminErrorText(failure(auditRefusal), "Fallback.")).toBe("string");
});

test("a 422 validation list, a number, a blank string and a message that is not text give the fallback", () => {
  const list = [{ loc: ["query", "limit"], msg: "ensure this value is less than or equal to 200", type: "value_error" }];
  expect(adminReadError(failure(list, 422), "Fallback.")).toBe("Fallback.");
  expect(detailText(503, "Fallback.")).toBe("Fallback.");
  expect(detailText("   ", "Fallback.")).toBe("Fallback.");
  expect(detailText({ code: "x", message: { nested: true } }, "Fallback.")).toBe("Fallback.");
  expect(detailText({ code: "x", message: "" }, "Fallback.")).toBe("Fallback.");
  expect(detailText(null, "Fallback.")).toBe("Fallback.");
});

test("no response at all gives the fallback, not the HTTP client's sentence", () => {
  expect(adminReadError(new Error("Network Error"), "Fallback.")).toBe("Fallback.");
  expect(adminReadError({ message: "Request failed with status code 500", response: { status: 500, data: "<html>" } }, "Fallback."))
    .toBe("Fallback.");
  expect(adminReadError(undefined, "Fallback.")).toBe("Fallback.");
});

test("a refused read says the view was not shown; the server's action sentence is not used for a read", () => {
  const line = adminReadError(failure(auditRefusal), "Fallback.");
  expect(line).toBe(READ_NOT_SHOWN);
  expect(line).not.toMatch(/not performed/);
  expect(detailText(auditRefusal, "Fallback.", EXPORT_WORDS)).toBe(EXPORT_NOT_MADE);
});

test("for an action the same refusal keeps the server's own sentence", () => {
  expect(adminErrorText(failure(auditRefusal), "Action failed.")).toBe(auditRefusal.message);
});

test("only a code the caller names gets the caller's words, and only its own keys count", () => {
  expect(detailText({ code: "toString", message: "From the server." }, "Fallback.", READ_WORDS)).toBe("From the server.");
  expect(detailText({ code: "other", message: "From the server." }, "Fallback.", READ_WORDS)).toBe("From the server.");
  expect(detailText({ code: AUDIT_UNAVAILABLE }, "Fallback.", { [AUDIT_UNAVAILABLE]: "" })).toBe("Fallback.");
  expect(detailText({ code: 7, message: "From the server." }, "Fallback.", { 7: "Named." })).toBe("From the server.");
});

test("the refusal is recognised by its code and nothing else", () => {
  expect(isAuditUnavailable(failure(auditRefusal))).toBe(true);
  expect(isAuditUnavailable(failure("audit_unavailable"))).toBe(false);
  expect(isAuditUnavailable(failure({ code: "editor_receipt_unknown" }, 404))).toBe(false);
  expect(isAuditUnavailable(new Error("Lost"))).toBe(false);
});

test("the three lines say what was not done and what to do next", () => {
  expect(READ_NOT_SHOWN).toBe("Not shown. The record of this view could not be saved, so nothing was returned. Try again in a moment.");
  expect(EXPORT_NOT_MADE).toBe("Not exported. The record of this export could not be saved, so no file was produced. Try again in a moment.");
  expect(RECEIPT_NOT_RETURNED).toBe("The receipt was not returned: the record of this check could not be saved. Your change stays held. Check again in a moment.");
});
