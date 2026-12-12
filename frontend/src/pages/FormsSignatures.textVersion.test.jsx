// FF-30-R005 PR A (#1701 item 7): the confirmation names the stored agreement text version a send uses, the send names
// it back, a newer version stored meanwhile is refused (the words stay, the confirmation closes and the list reloads),
// and an earlier envelope kept with another version is said in words.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../components/QuickAddSheet", () => () => null);
import { toast } from "sonner";
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const LIST = "/document-signatures/requests";
const TEXTS = "/document-signatures/templates/t1/texts";
const v1 = { version_id: "agr_txt_1", version: 1, sha256: "a".repeat(64) };
const v2 = { version_id: "agr_txt_2", version: 2, sha256: "b".repeat(64) };
const v3 = { version_id: "agr_txt_3", version: 3, sha256: "c".repeat(64) };
const notFound = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
const request = (id, extra = {}) => ({
  id, display_name: `Agreement ${id}`, status: "draft", workflow_kind: "provider_signature", minor_status: "adult",
  document_type: "boarding_facility_services_agreement", signer_roles: ["subject"], template_id: "t1", ...extra,
});
const history = latest => ({ template_id: "t1", latest_version: latest,
  versions: [{ id: `agr_txt_${latest}`, version: latest, sha256: "f".repeat(64), hash_verified: true }], failing_version_ids: [] });

let listed = [];
let latest = 2;
function wire({ mode = "live", requests, terms = false }) {
  listed = requests;
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") {
      return mode ? Promise.resolve({ data: { mode, document_types: ["boarding_facility_services_agreement"] } }) : notFound();
    }
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [{ id: "t1", display_name: "T", document_type: "x", status: "active" }] } });
    if (url === LIST) return Promise.resolve({ data: { requests: listed, boarding_agreement_terms_enabled: terms } });
    if (url === TEXTS) return Promise.resolve({ data: history(latest) });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const reads = path => api.get.mock.calls.filter(([url]) => url === path).length;
const open = async (label = "Send for signature: Agreement r1") => {
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: label })); });
};
const panel = () => screen.queryByRole("group", { name: /Agreement r1/ });
const press = async name => { await act(async () => { fireEvent.click(screen.getByRole("button", { name })); }); };
const sent = extra => ({ data: { docusign_send: { state: "sent", mode: "live", adopted_earlier_envelope: false, text_version: v2, ...extra } } });

beforeEach(() => { jest.clearAllMocks(); latest = 2; });

test("the confirmation names the version a send uses, and the send names it back", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue(sent());
  await show();
  await open();
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("This sends version 2 of the stored agreement text.");
  await press("Send now");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, { agreement_text_version_id: "agr_txt_2", agreement_text_sha256: "b".repeat(64) });
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(toast.warning).not.toHaveBeenCalled();
});

test("a row the list names no version for says none and posts as before", async () => {
  wire({ requests: [request("r1")] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent", mode: "live" } } });
  await show();
  await open();
  expect(screen.queryByTestId("docusign-send-text-version")).toBeNull();
  await press("Send now");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, {});
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
});

test("a newer stored version: its words stay, the confirmation closes, and the next one names the new version", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const words = "The stored text of this agreement is now version 3, not the version you reviewed. Review version 3, then send it.";
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: words } } } });
  await show();
  const before = reads(LIST);
  const textsBefore = reads(TEXTS);
  await open();
  listed = [request("r1", { agreement_text: v3 })];
  latest = 3;
  await press("Send now");
  expect(screen.getByRole("alert")).toHaveTextContent(words);
  expect(panel()).toBeNull();
  expect(toast.success).not.toHaveBeenCalled();
  expect(reads(LIST)).toBe(before + 1);
  // The stored text versions are read again too, so the version to review is the one shown.
  expect(reads(TEXTS)).toBe(textsBefore + 1);
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");

  api.post.mockResolvedValueOnce(sent({ text_version: v3 }));
  await open();
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("This sends version 3 of the stored agreement text.");
  await press("Send now");
  expect(api.post).toHaveBeenLastCalledWith(`${LIST}/r1/docusign-send`, { agreement_text_version_id: "agr_txt_3", agreement_text_sha256: "c".repeat(64) });
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
});

test("another refusal keeps the confirmation open as before", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: { code: "signer_unavailable", message: "The signer has no email address." } } } });
  await show();
  const before = reads(LIST);
  await open();
  await press("Send now");
  expect(screen.getByRole("alert")).toHaveTextContent("The signer has no email address.");
  expect(panel()).not.toBeNull();
  expect(reads(LIST)).toBe(before);
});

test.each([
  ["another version", v1, "An earlier send of this agreement was found and kept. It went with version 1 of the stored text, not version 2."],
  ["a version not on record", null, "An earlier send of this agreement was found and kept. Which version of the stored text it went with isn't on record."],
])("an earlier envelope kept with %s is said in words", async (_case, went, words) => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue(sent({ adopted_earlier_envelope: true, text_version: went }));
  await show();
  await open();
  await press("Send now");
  expect(toast.warning).toHaveBeenCalledWith(words);
  expect(toast.success).not.toHaveBeenCalled();
});

test("an earlier envelope kept with the version named is an ordinary send", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue(sent({ adopted_earlier_envelope: true, text_version: v2 }));
  await show();
  await open();
  await press("Send now");
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(toast.warning).not.toHaveBeenCalled();
});

test("the remaining guardian copies name the version too", async () => {
  wire({ requests: [request("r1", { status: "sent", minor_status: "minor_13_to_17", agreement_text: v2,
    guardian_copies: { sent: 1, not_sent: 1 } })] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent_to_guardians", mode: "live", guardian_copies_sent: 1, guardian_copies_not_sent: 0 } } });
  await show();
  await open("Send the remaining copies: Agreement r1");
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("This sends version 2 of the stored agreement text.");
  await press("Send now");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, { agreement_text_version_id: "agr_txt_2", agreement_text_sha256: "b".repeat(64) });
});

test("a fixed-term send names the version with the confirmed mode; checking an earlier envelope names none", async () => {
  const term = { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none", subject_name: "Owner" };
  wire({ terms: true, requests: [request("r1", { agreement_text: v2,
    boarding_offer: { ...term, recovery: true, countersigner_name: "First", fresh_offer: { ...term, countersigner_name: "Second" } } })] });
  api.post.mockResolvedValue({ data: { status: "sent", docusign_send: { state: "sent", mode: "live", adopted_earlier_envelope: false, text_version: v2 } } });
  await show();
  await open("Check earlier envelope: Agreement r1");
  expect(screen.queryByTestId("docusign-send-text-version")).toBeNull();
  await press("Cancel");
  await open();
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("version 2");
  await press("Send now");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, {
    boarding_confirmed_mode: "live", agreement_text_version_id: "agr_txt_2", agreement_text_sha256: "b".repeat(64) });
});

test("the recovery check posts no version", async () => {
  const term = { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none", subject_name: "Owner" };
  wire({ terms: true, requests: [request("r1", { agreement_text: v2,
    boarding_offer: { ...term, recovery: true, countersigner_name: "First", fresh_offer: { ...term, countersigner_name: "Second" } } })] });
  api.post.mockResolvedValue({ data: { status: "draft" } });
  await show();
  await open("Check earlier envelope: Agreement r1");
  await press("Check earlier envelope");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, { boarding_recovery_only: true });
});

test("with sending switched off, reloading the list never reads the text versions again", async () => {
  wire({ mode: null, requests: [request("r1")] });
  await show();
  expect(reads(TEXTS)).toBe(1);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(reads(LIST)).toBe(2);
  expect(reads(TEXTS)).toBe(1);
});

test("with sending on, a reload whose mode read lands after the list reads the text versions once more, not twice", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  const textsBefore = reads(TEXTS);
  let landMode;
  api.get.mockImplementation(url => (url === "/document-signatures/docusign-send/mode"
    ? new Promise(resolve => { landMode = () => resolve({ data: { mode: "live", document_types: ["boarding_facility_services_agreement"] } }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(reads(TEXTS)).toBe(textsBefore);          // the list is in; its mode read is not
  await act(async () => { landMode(); });
  expect(reads(TEXTS)).toBe(textsBefore + 1);
});

test("a row that named no version and kept an earlier envelope is an ordinary send", async () => {
  wire({ requests: [request("r1")] });
  api.post.mockResolvedValue(sent({ adopted_earlier_envelope: true, text_version: v1 }));
  await show();
  await open();
  await press("Send now");
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(toast.warning).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a reload that names another version closes the confirmation and says so; nothing is sent", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue(sent({ text_version: v3 }));
  await show();
  await open();
  listed = [request("r1", { agreement_text: v3 })];
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(panel()).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "The stored text of this agreement is now version 3, not the version this was opened with. Review version 3, then send it.");
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
  await open();
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("This sends version 3 of the stored agreement text.");
  await press("Send now");
  expect(api.post).toHaveBeenCalledWith(`${LIST}/r1/docusign-send`, { agreement_text_version_id: "agr_txt_3", agreement_text_sha256: "c".repeat(64) });
});

test("a confirmation opened with no version is closed too when a reload names one", async () => {
  wire({ requests: [request("r1")] });
  await show();
  await open();
  expect(screen.queryByTestId("docusign-send-text-version")).toBeNull();
  listed = [request("r1", { agreement_text: v3 })];
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(panel()).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("The stored text of this agreement is now version 3. Review version 3, then send it.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a reload naming the same version leaves the confirmation open", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  await show();
  await open();
  listed = [request("r1", { agreement_text: { ...v2 } })];
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(within(panel()).getByTestId("docusign-send-text-version")).toHaveTextContent("version 2");
  expect(screen.queryByRole("alert")).toBeNull();
});

const MODE = "/document-signatures/docusign-send/mode";

async function refusedWhileTheListIsSlow(extra, { lateMode = false } = {}) {
  wire({ terms: Boolean(extra.boarding_offer), requests: [request("r1", { agreement_text: v2, ...extra })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  const held = {};
  const hold = url => new Promise(resolve => { held[url] = () => resolve(wired(url)); });
  api.get.mockImplementation(url => (url === LIST || (lateMode && url === MODE) ? hold(url) : wired(url)));
  await press("Send now");
  await act(async () => { held[LIST](); });            // the list lands first
  if (lateMode) await act(async () => { held[MODE](); });   // then, separately, its mode read
  return screen.getByRole("button", { name: "Send for signature: Agreement r1" });
}

test.each([
  ["an adult's agreement, the list slow", {}, {}],
  ["a fixed-term offer, the list slow", { boarding_offer: { effective_from: "2025-10-01", effective_through: "2026-12-31",
    continuation: "none", subject_name: "Owner" } }, {}],
  ["an adult's agreement, the mode read after the list", {}, { lateMode: true }],
])("focus returns to the opening button once it is back: %s", async (_case, extra, timing) => {
  expect(await refusedWhileTheListIsSlow(extra, timing)).toHaveFocus();
});

test("focus is not taken back from somewhere the person has moved to meanwhile", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  let land;
  api.get.mockImplementation(url => (url === LIST ? new Promise(resolve => { land = () => resolve(wired(url)); }) : wired(url)));
  await press("Send now");
  const elsewhere = screen.getByTestId("forms-refresh");
  elsewhere.focus();
  await act(async () => { land(); });
  expect(elsewhere).toHaveFocus();
});

test("a pending focus is dropped when the reloaded list no longer offers the action, and never jumps later", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  listed = [request("r1", { status: "sent", agreement_text: v3 })];       // sent from elsewhere meanwhile
  await press("Send now");
  expect(screen.queryByRole("button", { name: "Send for signature: Agreement r1" })).toBeNull();
  listed = [request("r1", { agreement_text: v3 })];
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).not.toHaveFocus();
});

test("a refusal whose reload fails still gives focus back to the button that is there", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  api.get.mockImplementation(url => (url === LIST ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await press("Send now");
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).toHaveFocus();
});

test("a pending focus is dropped when the reload's mode read finds sending off, and never jumps when it is back on", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  api.get.mockImplementation(url => (url === MODE ? notFound() : wired(url)));
  await press("Send now");
  expect(screen.queryByRole("button", { name: "Send for signature: Agreement r1" })).toBeNull();
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).not.toHaveFocus();
});

test("a reload during a send leaves the confirmation open; a failed send keeps its words, and the new version is added", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  let fail;
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { fail = () => reject({ response: { status: 500 } }); }));
  await show();
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); });
  listed = [request("r1", { agreement_text: v3 })];
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(panel()).not.toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  await act(async () => { fail(); });
  expect(panel()).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Could not send this agreement. Refresh to see whether it went before trying again. "
    + "The stored text of this agreement is now version 3, not the version this was opened with. Review version 3, then send it.");
});

test("after a newer version is refused, focus returns to the button that opened the confirmation", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  await press("Send now");
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).toHaveFocus();
});

test("a reload while a draft is written leaves the card as its author saw it, says so, and the save is checked against it", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  let saves = 0;
  api.post.mockImplementation(url => {
    if (url !== TEXTS) return Promise.resolve(sent());
    saves += 1;
    return saves === 1
      ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Version 3 was stored since." } } } })
      : Promise.resolve({ data: {} });
  });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My new wording" } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 2");
  expect(screen.getByTestId("agreement-text-missed")).toHaveTextContent(
    "These versions may be out of date: a newer one may have been stored while you were writing. Save or clear your draft to see the latest.");
  expect(screen.getByTestId("agreement-text-save")).toHaveTextContent("Add as version 3");
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(api.post).toHaveBeenLastCalledWith(TEXTS, { text: "My new wording", expected_latest_version: 2 });
  // Refused, as on main; the refusal's own read shows version 3, and the next save goes against it.
  expect(screen.getByTestId("agreement-text-message")).toHaveTextContent("Version 3 was stored since.");
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(api.post).toHaveBeenLastCalledWith(TEXTS, { text: "My new wording", expected_latest_version: 3 });
});
test("spaces alone are not a draft: a reload still refreshes the card", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue({ data: {} });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "   " } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "   Words" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(api.post).toHaveBeenLastCalledWith(TEXTS, { text: "   Words", expected_latest_version: 3 });
});
test("a refresh missed while drafting is made once the draft is cleared", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockResolvedValue({ data: {} });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "First try" } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 2");
  await act(async () => { fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "" } }); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "Second try" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(api.post).toHaveBeenLastCalledWith(TEXTS, { text: "Second try", expected_latest_version: 3 });
});
test("with sending switched off the card saves a draft as before: against the latest version it shows", async () => {
  wire({ mode: null, requests: [request("r1")] });
  let saves = 0;
  api.post.mockImplementation(() => {
    saves += 1;
    return saves === 1
      ? Promise.reject({ response: { status: 422, data: { detail: { code: "agreement_text_too_long", message: "This text is too long." } } } })
      : Promise.resolve({ data: {} });
  });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "Long wording" } });
  latest = 3;                                             // stored by someone else meanwhile; the refusal's reload shows it
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(api.post).toHaveBeenLastCalledWith(TEXTS, { text: "Long wording", expected_latest_version: 3 });
});

test("a reload whose mode read fails leaves the card as it was", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  latest = 3;
  const textsBefore = reads(TEXTS);
  api.get.mockImplementation(url => (url === MODE ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(reads(TEXTS)).toBe(textsBefore);
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 2");
});
test("a draft begun before the first mode read lands is not moved by the refresh that follows", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let landMode;
  api.get.mockImplementation(url => (url === MODE ? new Promise(resolve => { landMode = () => resolve(wired(url)); }) : wired(url)));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "Early wording" } });
  latest = 3;
  await act(async () => { landMode(); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 2");
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
});
test("a pending focus is dropped when a newer load fails before the refusal's reload settled", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  api.get.mockImplementation(url => (url === MODE ? new Promise(() => {}) : wired(url)));   // the reload's mode read never lands
  await press("Send now");
  api.get.mockImplementation(url => (url === LIST ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // a newer load, which fails
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).not.toHaveFocus();
});

test("an older versions read landing late never rolls the card back", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Version 4 was stored since." } } } })
    : Promise.resolve(sent())));
  await show();
  let landOlder;
  api.get.mockImplementation(url => (url === TEXTS
    ? new Promise(resolve => { landOlder = () => resolve({ data: history(3) }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // its read is held
  latest = 4;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // refused; its read finds 4
  await act(async () => { landOlder(); });                                                   // the older read lands last
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 4");
  expect(screen.getByTestId("agreement-text-save")).toHaveTextContent("Add as version 5");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
});

test("an older versions read failing late leaves no message once a newer one is shown", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  let failOlder;
  api.get.mockImplementation(url => (url === TEXTS
    ? new Promise((_, reject) => { failOlder = () => reject({ response: { status: 503 } }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // its read is held
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // a newer read is shown
  await act(async () => { failOlder(); });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-message")).toBeNull();
});

test("a slower save reload never clears the line for a newer refresh missed while drafting", async () => {
  wire({ requests: [request("r1", { agreement_text: v3 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Version 3 was stored since." } } } })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  let landSaveRead;
  api.get.mockImplementation(url => (url === TEXTS
    ? new Promise(resolve => { landSaveRead = () => resolve({ data: history(3) }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // refused; its read is held
  latest = 4;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // a newer refresh, missed
  await act(async () => { landSaveRead(); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
});

test("a refresh that fails while drafting is made again once the draft is cleared", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
  expect(screen.queryByTestId("agreement-text-message")).toBeNull();
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "" } }); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
});

test("a replay that fails says so and drops the line", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "" } }); });
  expect(screen.queryByTestId("agreement-text-missed")).toBeNull();
  expect(screen.getByTestId("agreement-text-message")).toHaveTextContent("The stored versions could not be refreshed. Try again shortly.");
});

test("the line shows with the card folded", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });    // folded, draft kept
  expect(screen.queryByTestId("agreement-text-draft")).toBeNull();
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
});

test("a card hidden by a refused save's read comes back on the next refresh, draft or not", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Changed." } } } })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 403 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(screen.queryByTestId("agreement-text-toggle")).toBeNull();
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  // The draft was written against versions it no longer shows, so it went with the hidden card.
  expect(screen.getByTestId("agreement-text-draft")).toHaveValue("");
});

test("an older read landing after a newer one hid the card never shows it again", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  let landOlder;
  api.get.mockImplementation(url => (url === TEXTS
    ? new Promise(resolve => { landOlder = () => resolve({ data: history(2) }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // its read is held
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 404 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // a newer read: switched off
  expect(screen.queryByTestId("agreement-text-toggle")).toBeNull();
  await act(async () => { landOlder(); });
  expect(screen.queryByTestId("agreement-text-toggle")).toBeNull();
});

test("an older refresh landing late never lowers the newest missed one, so a save reload keeps the line", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Changed." } } } })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  const held = url => new Promise(resolve => { landings.push(() => resolve({ data: history(3) })); });
  const landings = [];
  api.get.mockImplementation(url => (url === TEXTS ? held(url) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // an older refresh, held
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // refused; its reload held
  latest = 4;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // the newest refresh, missed
  await act(async () => { landings[0](); });                                                  // the older refresh lands
  await act(async () => { landings[1](); });                                                  // then the save's reload
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
});

test("a refresh that succeeds after one that failed takes the failure's words away", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-message")).toHaveTextContent("could not be refreshed");
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-message")).toBeNull();
});

test("a save refusal's words stay when its reload succeeds", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Version 3 was stored since." } } } })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });
  expect(screen.getByTestId("agreement-text-message")).toHaveTextContent("Version 3 was stored since.");
});

test("a card hidden while a draft is written says, when it comes back, that the draft was not kept", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Version 3 was stored since." } } } })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  latest = 3;
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });   // refused: its words show
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording, again" } });
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });         // switched off mid-draft
  expect(screen.queryByTestId("agreement-text-toggle")).toBeNull();
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-draft")).toHaveValue("");
  expect(screen.getByTestId("agreement-text-draft-dropped")).toHaveTextContent(
    "This card was hidden while you were writing, so your unsaved draft was not kept.");
  expect(screen.queryByTestId("agreement-text-message")).toBeNull();          // the old refusal's words went with it
  // Writing again takes the notice away.
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "New start" } });
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
});

test.each([
  ["another hide", () => notFound()],
  ["a failed read", () => Promise.reject({ response: { status: 503 } })],
])("the draft-not-kept notice outlasts %s before the card comes back", async (_case, between) => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // hidden mid-draft
  api.get.mockImplementation(url => (url === TEXTS ? between() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-draft-dropped")).toBeInTheDocument();
});

test("an older read landing after a newer one failed leaves the failure's words", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  let landOlder;
  api.get.mockImplementation(url => (url === TEXTS
    ? new Promise(resolve => { landOlder = () => resolve({ data: history(2) }); })
    : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // held
  api.get.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // the newest read fails
  await act(async () => { landOlder(); });
  expect(screen.getByTestId("agreement-text-message")).toHaveTextContent("could not be refreshed");
});

test("a draft stored by a save in flight when the card was hidden is not called lost", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let store;
  api.post.mockImplementation(url => (url === TEXTS ? new Promise(resolve => { store = () => resolve({ data: {} }); }) : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // in flight
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // hidden meanwhile
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { store(); });                                                        // stored; its reload shows it
  expect(screen.getByTestId("agreement-text-toggle")).toHaveTextContent("version 3");
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
});

test("a card hidden with no draft comes back with no notice", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toBeInTheDocument();
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
});

test("the draft-not-kept notice shows with the card folded", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });     // folded, draft kept
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.queryByTestId("agreement-text-draft")).toBeNull();
  expect(screen.getByTestId("agreement-text-draft-dropped")).toBeInTheDocument();
});

test("a hide older than a newer refresh missed while drafting is ignored: the draft stays", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  let hideLate;
  api.get.mockImplementation(url => (url === TEXTS ? new Promise((_, reject) => { hideLate = () => reject({ response: { status: 404 } }); }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // an older read, held
  latest = 3;
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });          // a newer one, missed
  await act(async () => { hideLate(); });
  expect(screen.getByTestId("agreement-text-draft")).toHaveValue("My wording");
  expect(screen.getByTestId("agreement-text-missed")).toBeInTheDocument();
});

test.each([
  ["stored", true],
  ["refused", false],
])("a hide while a save is in flight says the draft was not kept only once the save is %s without it", async (_case, stored) => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let settle;
  api.post.mockImplementation(url => (url === TEXTS
    ? new Promise((resolve, reject) => { settle = () => (stored ? resolve({ data: {} })
      : reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Changed." } } } })); })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // in flight
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // hidden
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // back, the save still in flight
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
  await act(async () => { settle(); });
  if (stored) expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
  else expect(screen.getByTestId("agreement-text-draft-dropped")).toBeInTheDocument();
});

test("a refused save whose own reload hides the card still says, when it comes back, that the draft was not kept", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  api.post.mockImplementation(url => (url === TEXTS ? Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }) : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // switched off mid-edit
  expect(screen.queryByTestId("agreement-text-toggle")).toBeNull();
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-draft-dropped")).toBeInTheDocument();
});

test("a refused save never puts the notice above a new draft begun meanwhile", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let refuse;
  api.post.mockImplementation(url => (url === TEXTS
    ? new Promise((_, reject) => { refuse = () => reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Changed." } } } }); })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // in flight
  api.get.mockImplementation(url => (url === TEXTS ? notFound() : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // hidden: draft dropped
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // back
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "A new start" } });
  await act(async () => { refuse(); });
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
  expect(screen.getByTestId("agreement-text-draft")).toHaveValue("A new start");
});

test("a refresh hide landing just after a stored save, before a render, never calls the draft lost", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let store;
  api.post.mockImplementation(url => (url === TEXTS ? new Promise(resolve => { store = () => resolve({ data: {} }); }) : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // in flight
  let hideLate;
  api.get.mockImplementation(url => (url === TEXTS ? new Promise((_, reject) => { hideLate = () => reject({ response: { status: 404 } }); }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // its read is held
  api.get.mockImplementation(wired);
  await act(async () => { hideLate(); store(); });                                            // both land before a render
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-toggle")).toBeInTheDocument();
  expect(screen.queryByTestId("agreement-text-draft-dropped")).toBeNull();
});

test("a hide landing just before a refused save, before a render, still says the draft was not kept", async () => {
  wire({ requests: [request("r1", { agreement_text: v2 })] });
  const wired = api.get.getMockImplementation();
  let refuse;
  api.post.mockImplementation(url => (url === TEXTS
    ? new Promise((_, reject) => { refuse = () => reject({ response: { status: 409, data: { detail: { code: "agreement_text_changed", message: "Changed." } } } }); })
    : Promise.resolve(sent())));
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-toggle")); });
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "My wording" } });
  await act(async () => { fireEvent.click(screen.getByTestId("agreement-text-save")); });     // in flight
  let hideLate;
  api.get.mockImplementation(url => (url === TEXTS ? new Promise((_, reject) => { hideLate = () => reject({ response: { status: 404 } }); }) : wired(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });           // its read is held
  api.get.mockImplementation(wired);
  await act(async () => {                                                                     // both land before a render
    hideLate();
    for (let i = 0; i < 10; i += 1) await Promise.resolve();                                  // the hide's handling, first
    refuse();
  });
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByTestId("agreement-text-draft")).toHaveValue("");
  expect(screen.getByTestId("agreement-text-draft-dropped")).toBeInTheDocument();
});

test("a fixed-term refusal whose reload fails keeps the focus until the button can take it", async () => {
  const term = { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none", subject_name: "Owner" };
  wire({ terms: true, requests: [request("r1", { agreement_text: v2, boarding_offer: term })] });
  const wired = api.get.getMockImplementation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "agreement_text_version_changed", current_version: 3, message: "Now version 3." } } } });
  await show();
  await open();
  api.get.mockImplementation(url => (url === LIST ? Promise.reject({ response: { status: 503 } }) : wired(url)));
  await press("Send now");
  const button = screen.getByRole("button", { name: "Send for signature: Agreement r1" });
  expect(button).toBeDisabled();                                   // the lists failed: a fixed-term choice waits
  // Focus is still inside this row's send controls (on the panel's element, which React reuses for the button row),
  // and a later good load leaves it there: fireEvent.click moves no focus, as another row's afterSend or a refusal's
  // own reload wouldn't. A person's click on Refresh would focus that button instead, and the moved-elsewhere guard
  // then keeps it there.
  expect(screen.getByTestId("docusign-send-r1")).toContainElement(document.activeElement);
  api.get.mockImplementation(wired);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.getByRole("button", { name: "Send for signature: Agreement r1" })).toHaveFocus();
});
