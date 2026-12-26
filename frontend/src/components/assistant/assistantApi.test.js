// How each answer the server can give the chat reads on screen (assistantApi.refusalOf), with the server's own words
// and codes from backend/routes/assistant_chat.py, core/assistant/access.py and core/paywall_gate.py.
import fs from "fs";
import path from "path";
import { NO_CONNECTION, NOT_AVAILABLE_HERE, NOT_SENT, refusalOf, UNPAID_WORKSPACE_CODE } from "./assistantApi";

const ROOT = path.resolve(__dirname, "../../../..");
const ROUTE = fs.readFileSync(path.join(ROOT, "backend/routes/assistant_chat.py"), "utf8");
const ACCESS = fs.readFileSync(path.join(ROOT, "backend/core/assistant/access.py"), "utf8");

const failed = (status, detail, headers = {}) => ({ response: { status, data: { detail }, headers } });

test("the codes and words are the server's", () => {
  expect(ROUTE).toContain(`UNPAID_WORKSPACE_CODE = "${UNPAID_WORKSPACE_CODE}"`);
  expect(ACCESS).toContain(`NOT_AVAILABLE = "${NOT_AVAILABLE_HERE}"`);
});

test("a person in their own workspace with no plan gets the plan page", () => {
  const refusal = refusalOf(failed(403, "Choose a plan to use the AI assistant.", { "x-refusal-code": "unpaid_workspace" }));
  expect(refusal).toEqual({ message: "Choose a plan to use the AI assistant.", choosePlan: true });
});

test("someone in a barn that never paid keeps the words, with no link", () => {
  const refusal = refusalOf(failed(403, "Ask the account owner to choose a plan.", { "x-refusal-code": "unpaid_barn" }));
  expect(refusal).toEqual({ message: "Ask the account owner to choose a plan." });
});

test("the read-only refusal of a free period that ended keeps its words, for both", () => {
  const words = "Your free period has ended. Choose a plan to add or change records.";
  expect(refusalOf(failed(403, words, { "x-refusal-code": "free_period_read_only" }))).toEqual({ message: words });
});

test("today's limit says when the questions come back", () => {
  const refusal = refusalOf(failed(429, {
    code: "daily_limit", whose: "person", resets_at: "2026-12-21T05:00:00Z",
    message: "You've asked today's 30 questions. You can ask again after the daily reset.",
  }));
  expect(refusal.dailyLimit).toBe(true);
  expect(refusal.message).toMatch(/^You've asked today's 30 questions\. You can ask again after the daily reset\. The daily reset is at \d{1,2}:\d{2} [AP]M\.$/);
  expect(refusalOf(failed(429, { code: "daily_limit", message: "Used up." })).message).toBe("Used up.");
});

test("the assistant switched off shows nothing of it", () => {
  expect(refusalOf(failed(404, "Not Found"))).toEqual({ message: NOT_AVAILABLE_HERE, off: true });
});

test("a refusal the server words is shown in its words", () => {
  expect(refusalOf(failed(503, "The AI assistant isn't set up yet."))).toEqual({ message: "The AI assistant isn't set up yet." });
  expect(refusalOf(failed(429, { code: "report_limit", message: "You've reported 20 answers today." })))
    .toEqual({ message: "You've reported 20 answers today." });
});

test("a question the server could not accept, or a refusal with no words, asks to try again", () => {
  expect(refusalOf(failed(422, [{ msg: "too long" }]))).toEqual({ message: NOT_SENT });
  expect(refusalOf(failed(500, undefined))).toEqual({ message: NOT_SENT });
});

test("no answer from the server says so, and not that nothing was sent", () => {
  expect(refusalOf(new Error("Network Error"))).toEqual({ message: NO_CONNECTION, offline: true });
  expect(refusalOf(Object.assign(new Error("refused"), { refusedOnReturn: true }))).toEqual({ message: NOT_SENT });
});

test("a permission still to be given, or a notice that changed, says to ask for it, in the server's words", () => {
  const needed = "Allow your questions to go to Anthropic before you ask.";
  expect(refusalOf(failed(403, needed, { "x-refusal-code": "assistant_permission_needed" }))).toEqual({ message: needed, askPermission: true });
  const changed = "This notice has changed. Please read it again.";
  expect(refusalOf(failed(409, { code: "notice_changed", message: changed }))).toEqual({ message: changed, askPermission: true });
  const elsewhere = "Your permission was changed somewhere else. Please try again.";
  expect(refusalOf(failed(409, { code: "permission_changed", message: elsewhere }))).toEqual({ message: elsewhere, askPermission: true });
  expect(refusalOf(failed(409, { code: "something_else", message: changed })).askPermission).toBeUndefined();
});
