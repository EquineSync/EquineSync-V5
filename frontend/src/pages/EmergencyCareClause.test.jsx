// #1597: a barn's owner or manager, or a trainer, fills in the emergency care clause's blanks; its clients approve it.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { cleanup, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { toast } from "sonner";
import { api } from "../lib/api";
import EmergencyCareClause from "./EmergencyCareClause";
import EmergencyCareClausePrompt from "../components/EmergencyCareClausePrompt";
import EmergencyCareClauseApprovals, { APPROVE_BOX, CLAUSE_CHANGED } from "../components/EmergencyCareClauseApprovals";
import { APPROVAL_UNCONFIRMED, CLAUSE_CHOICES, SAVE_UNCONFIRMED, blanksFrom, choicesFor, emptyForm, formFrom } from "../lib/emergencyCareClause";

const BLANKS = { default_approval_limit: 1500, reimbursement_days: 30, alternate_contact: true, exclude_listed_providers: false,
  include_euthanasia: false, gross_negligence_exception: true, default_after_sale: true, printed_copy: false,
  default_approvers: ["owner", "manager"] };
const PREVIEW = { title: "Emergency Veterinary Care; Pre-Authorization", paragraphs: ["1. Owner's instructions. …", "2. Reaching Owner first. …"] };
const CURRENT = { id: "v1", party: "barn", party_id: "b1", party_name: "Meadow Barn", version: 1, blanks: BLANKS, ...PREVIEW,
  template_version: "2026-12-17",
  sha256: "a".repeat(64), created_at: "2026-12-17", created_by_name: "Morgan Manager" };
const MINE = (over = {}) => ({ party: "barn", party_id: "b1", template_version: "2026-12-17", current: null, approvals: [], ...over });
const withoutBasedOn = ({ based_on: _basedOn, ...blanks }) => blanks;     // as the server stores a save's blanks
const refused = (status, detail) => Object.assign(new Error("refused"), { response: { status, data: { detail } } });

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); toast.success.mockReset(); toast.error.mockReset(); });

const fillEveryBlank = ({ approvers = true } = {}) => {
  fireEvent.change(screen.getByTestId("clause-default-approval-limit"), { target: { value: "1500" } });
  fireEvent.change(screen.getByTestId("clause-reimbursement-days"), { target: { value: "30" } });
  if (approvers) { fireEvent.click(screen.getByTestId("clause-approver-manager")); fireEvent.click(screen.getByTestId("clause-approver-owner")); }
  for (const c of CLAUSE_CHOICES) {
    fireEvent.click(screen.getByTestId(`clause-choice-${c.key}-${BLANKS[c.key] ? "include" : "leave-out"}`));
  }
};

// ------------------------------------------------------------------ the blanks

test("the blanks are complete only when every one is answered with a valid value", () => {
  const form = { ...emptyForm(), default_approval_limit: "1500", reimbursement_days: "30", default_approvers: ["manager", "owner"],
    ...Object.fromEntries(CLAUSE_CHOICES.map((c) => [c.key, BLANKS[c.key]])) };
  expect(blanksFrom(form, "barn")).toEqual(BLANKS);                       // the approvers in the clause's order
  const trainer = { ...BLANKS, default_approvers: ["trainer"] };                // as the server stores a trainer's
  expect(blanksFrom(form, "trainer")).toEqual(trainer);
  expect(blanksFrom({ ...form, default_approval_limit: "250.50" }, "barn").default_approval_limit).toBe(250.5);
  for (const amount of ["", "0", "-5", "1,500", "1.234", "abc"]) expect(blanksFrom({ ...form, default_approval_limit: amount }, "barn")).toBeNull();
  for (const days of ["", "0", "366", "3.5"]) expect(blanksFrom({ ...form, reimbursement_days: days }, "barn")).toBeNull();
  expect(blanksFrom({ ...form, default_approvers: [] }, "barn")).toBeNull();
  expect(blanksFrom({ ...form, default_approvers: [] }, "trainer")).toEqual(trainer);
  expect(blanksFrom({ ...form, printed_copy: null }, "barn")).toBeNull();
});

// ------------------------------------------------------------------ filling it in

test("a barn fills in every blank, reads the server's words, and saves the first version", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation(async (url, body) => (url.endsWith("/preview") ? { data: PREVIEW }
    : { data: MINE({ current: { ...CURRENT, blanks: withoutBasedOn(body) } }) }));
  render(<EmergencyCareClause />);
  expect(await screen.findByTestId("emergency-care-clause-incomplete")).toBeInTheDocument();
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
  fillEveryBlank();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", BLANKS));
  expect(await screen.findByTestId("emergency-care-clause-preview")).toHaveTextContent("1. Owner's instructions.");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause",
    { ...BLANKS, based_on: { party: "barn", party_id: "b1", version: 0 } }));
  expect(await screen.findByTestId("emergency-care-clause-current")).toHaveTextContent("Version 1");
  expect(screen.getByTestId("emergency-care-clause-approvals-none")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith("Saved as version 1. Your clients are asked to approve it.");
  expect(screen.getByTestId("emergency-care-clause-save")).toHaveTextContent("Saved");
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
});

test("nothing is chosen for a new clause, and no preview is asked for until every blank is answered", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  for (const c of CLAUSE_CHOICES) {
    expect(screen.getByTestId(`clause-choice-${c.key}-include`)).not.toBeChecked();
    expect(screen.getByTestId(`clause-choice-${c.key}-leave-out`)).not.toBeChecked();
  }
  fillEveryBlank({ approvers: false });
  await new Promise((r) => setTimeout(r, 500));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
});

test("Save waits for the server's words: nothing can be saved before they are shown", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation(() => new Promise(() => {}));           // the preview never answers
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", BLANKS));
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  expect(api.post).not.toHaveBeenCalledWith("/emergency-care-clause", expect.anything());
});

test("a trainer has no barn roles to choose", async () => {
  api.get.mockResolvedValue({ data: MINE({ party: "trainer", party_id: "t1" }) });
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  expect(screen.queryByTestId("clause-default-approvers")).toBeNull();
  fillEveryBlank({ approvers: false });
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", { ...BLANKS, default_approvers: ["trainer"] }));
});

test("a trainer's saved version reads as saved until a blank changes", async () => {
  const saved = { ...CURRENT, party: "trainer", party_id: "t1", blanks: { ...BLANKS, default_approvers: ["trainer"] } };
  api.get.mockResolvedValue({ data: MINE({ party: "trainer", party_id: "t1", current: saved }) });
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-preview");
  expect(screen.getByTestId("emergency-care-clause-save")).toHaveTextContent("Saved");
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
});

test("new approved wording can be saved from the same blanks", async () => {
  api.get.mockResolvedValue({ data: MINE({ template_version: "2027-01-05", current: CURRENT }) });   // newer wording than CURRENT's
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-preview");
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-save")).toBeEnabled());
  expect(screen.getByTestId("emergency-care-clause-save")).toHaveTextContent("Save as a New Version");
});

test("a saved version is shown with who has approved it, and only a changed blank can be saved again", async () => {
  api.get.mockResolvedValue({ data: MINE({ current: CURRENT, approvals: [{ user_id: "u1", user_name: "Olive Owner", approved_at: "2026-12-18" }] }) });
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  expect(await screen.findByTestId("emergency-care-clause-approvals")).toHaveTextContent("Olive Owner approved it 2026-12-18");
  expect(screen.getByTestId("clause-default-approval-limit")).toHaveValue("1500");
  await screen.findByTestId("emergency-care-clause-preview");
  expect(screen.getByTestId("emergency-care-clause-save")).toHaveTextContent("Saved");
  expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
  fireEvent.change(screen.getByTestId("clause-reimbursement-days"), { target: { value: "14" } });
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", { ...BLANKS, reimbursement_days: 14 }));
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-save")).toBeEnabled());
  expect(screen.getByTestId("emergency-care-clause-save")).toHaveTextContent("Save as a New Version");
});

test("a refused save says why and keeps the form", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation(async (url) => { if (url.endsWith("/preview")) return { data: PREVIEW };
    throw refused(409, "Someone else saved a new version just now. Reload to see it, then try again."); });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Someone else saved a new version just now. Reload to see it, then try again."));
  expect(screen.getByTestId("clause-reimbursement-days")).toHaveValue("30");
});

test("someone without a clause is told so, and a failed read can be tried again", async () => {
  api.get.mockRejectedValueOnce(refused(403, "no"));
  const { unmount } = render(<EmergencyCareClause />);
  expect(await screen.findByTestId("emergency-care-clause-unavailable")).toBeInTheDocument();
  unmount();
  api.get.mockRejectedValueOnce(refused(500, "down")).mockResolvedValueOnce({ data: MINE() });
  render(<EmergencyCareClause />);
  const failed = await screen.findByTestId("emergency-care-clause-failed");
  fireEvent.click(within(failed).getByText("Try Again"));
  expect(await screen.findByTestId("emergency-care-clause-incomplete")).toBeInTheDocument();
});

// ------------------------------------------------------------------ the dashboard prompt

const prompt = () => render(<MemoryRouter><EmergencyCareClausePrompt /></MemoryRouter>);

test("the dashboard asks a barn with nothing saved to fill it in", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  prompt();
  expect(await screen.findByTestId("emergency-care-clause-prompt-blank")).toBeInTheDocument();
  expect(screen.getByTestId("emergency-care-clause-prompt-open")).toHaveAttribute("href", "/emergency-care-clause");
  expect(screen.getByTestId("emergency-care-clause-prompt-open")).toHaveTextContent("Fill It In");
});

test("once saved, the dashboard says which version clients are approving", async () => {
  api.get.mockResolvedValue({ data: MINE({ current: CURRENT, approvals: [{ user_id: "a" }, { user_id: "b" }] }) });
  prompt();
  expect(await screen.findByTestId("emergency-care-clause-prompt-current")).toHaveTextContent("Version 1 is with your clients to approve. 2 clients have approved it.");
});

test("the dashboard shows nothing for an answer that names no barn or trainer", async () => {
  api.get.mockResolvedValue({ data: { current: null } });
  const { container } = prompt();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/emergency-care-clause/mine"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test.each([["switched off", refused(404, "Not Found")], ["not someone who fills one in", refused(403, "no")],
  ["a failed read", new Error("offline")]])("the dashboard shows nothing when %s", async (_name, err) => {
  api.get.mockRejectedValue(err);
  const { container } = prompt();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/emergency-care-clause/mine"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

// ------------------------------------------------------------------ a client approves

const WAITING = [{ ...CURRENT }, { ...CURRENT, id: "t1v2", party: "trainer", party_id: "t1", party_name: "Tess Trainer", version: 2,
  paragraphs: ["1. Trainer words."], sha256: "b".repeat(64) }];

test("a client reads every word and approves with the box ticked", async () => {
  api.get.mockResolvedValue({ data: { to_approve: WAITING } });
  api.post.mockResolvedValue({ data: { to_approve: [WAITING[1]] } });
  render(<EmergencyCareClauseApprovals />);
  expect(await screen.findByTestId("emergency-care-clause-waiting-t1v2")).toHaveTextContent("Tess Trainer (trainer), version 2");
  fireEvent.click(screen.getByTestId("emergency-care-clause-read-v1"));
  const dialog = await screen.findByTestId("emergency-care-clause-dialog");
  expect([...within(dialog).getByTestId("emergency-care-clause-text").querySelectorAll("p")].map((p) => p.textContent)).toEqual(CURRENT.paragraphs);
  expect(screen.getByTestId("emergency-care-clause-approve")).toBeDisabled();
  fireEvent.click(screen.getByLabelText(APPROVE_BOX));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/v1/approve", { sha256: CURRENT.sha256, agreed: true }));
  await waitFor(() => expect(screen.queryByTestId("emergency-care-clause-dialog")).toBeNull());
  expect(screen.queryByTestId("emergency-care-clause-waiting-v1")).toBeNull();
  expect(screen.getByTestId("emergency-care-clause-waiting-t1v2")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith("You approved Meadow Barn's emergency care clause.");
});

test("closing records nothing", async () => {
  api.get.mockResolvedValue({ data: { to_approve: WAITING } });
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-close"));
  await waitFor(() => expect(screen.queryByTestId("emergency-care-clause-dialog")).toBeNull());
  expect(api.post).not.toHaveBeenCalled();
});

test("a clause that changed since it was opened is read again, with the box cleared", async () => {
  const changed = { ...CURRENT, id: "v2", version: 2, paragraphs: ["1. The new words."], sha256: "c".repeat(64) };
  api.get.mockResolvedValueOnce({ data: { to_approve: [CURRENT] } }).mockResolvedValueOnce({ data: { to_approve: [changed] } });
  api.post.mockRejectedValue(refused(409, { code: "clause_changed", message: "changed" }));
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  expect(await screen.findByTestId("emergency-care-clause-error")).toHaveTextContent(CLAUSE_CHANGED);
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-text")).toHaveTextContent("1. The new words."));
  expect(screen.getByTestId("emergency-care-clause-box")).not.toBeChecked();
});

test("an approval with no answer says it couldn't be confirmed and that trying again is safe", async () => {
  api.get.mockResolvedValue({ data: { to_approve: [CURRENT] } });
  api.post.mockRejectedValue(Object.assign(new Error("offline"), { request: {} }));
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  expect(await screen.findByTestId("emergency-care-clause-error")).toHaveTextContent(APPROVAL_UNCONFIRMED);
  expect(screen.getByTestId("emergency-care-clause-dialog")).toBeInTheDocument();
  expect(toast.error).not.toHaveBeenCalled();                     // said in the dialog that is still open, not twice
});

test("a save with no answer says it couldn't be confirmed and that trying again is safe", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation(async (url) => { if (url.endsWith("/preview")) return { data: PREVIEW };
    throw Object.assign(new Error("offline"), { request: {} }); });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(SAVE_UNCONFIRMED));
});

// A server error with no words of ours (an unhandled error, or the proxy in front) may follow a write that stood: the
// save reads the clause back after storing it, and an approval reads what still waits. audit_unavailable stored nothing.
const SERVER_ERROR = Object.assign(new Error("server"), { response: { status: 500, data: "Internal Server Error" } });
const AUDIT_DOWN = refused(503, { code: "audit_unavailable", message: "The audit store did not confirm this action's record, so it was not performed." });

const approveWith = async (failure) => {
  api.get.mockResolvedValue({ data: { to_approve: [CURRENT] } });
  api.post.mockRejectedValue(failure);
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  return screen.findByTestId("emergency-care-clause-error");
};

const saveWith = async (failure) => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation(async (url) => { if (url.endsWith("/preview")) return { data: PREVIEW }; throw failure; });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
};

test("a server error with no words of ours leaves an approval unconfirmed", async () => {
  expect(await approveWith(SERVER_ERROR)).toHaveTextContent(APPROVAL_UNCONFIRMED);
});

test("a proxy's error page leaves an approval unconfirmed", async () => {
  const gateway = Object.assign(new Error("gateway"), { response: { status: 502, data: "<html>Bad Gateway</html>" } });
  expect(await approveWith(gateway)).toHaveTextContent(APPROVAL_UNCONFIRMED);
});

test("a server error with no words of ours leaves a save unconfirmed", async () => {
  await saveWith(SERVER_ERROR);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(SAVE_UNCONFIRMED));
});

test("the audit store being down says so in its own words: nothing was stored", async () => {
  expect(await approveWith(AUDIT_DOWN)).toHaveTextContent("The audit store did not confirm");
  cleanup();
  toast.error.mockReset();
  await saveWith(AUDIT_DOWN);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("The audit store did not confirm")));
});

test("\"not listed as excluded\" isn't offered, and is sent as left out", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  expect(screen.queryByTestId("clause-choice-exclude_listed_providers")).toBeNull();
  expect(CLAUSE_CHOICES.map((c) => c.key)).not.toContain("exclude_listed_providers");
  const form = { ...formFrom(BLANKS), exclude_listed_providers: true };
  expect(blanksFrom(form, "barn").exclude_listed_providers).toBe(false);      // not offered: always left out
  expect(screen.queryByTestId("emergency-care-clause-exclude-dropped")).toBeNull();
});

// #1588: while CARE_EMERGENCY_VET_LISTS_ENABLED is on (/mine says exclude_choice_offered), paragraph 3's choice is offered,
// a blank like the others: nothing chosen until the barn or trainer chooses.
test("with the vet lists on, \"not listed as excluded\" is offered, must be answered, and is sent as chosen", async () => {
  api.get.mockResolvedValue({ data: MINE({ exclude_choice_offered: true }) });
  api.post.mockImplementation(async (url, body) => (url.endsWith("/preview") ? { data: PREVIEW }
    : { data: MINE({ exclude_choice_offered: true, current: { ...CURRENT, blanks: withoutBasedOn(body) } }) }));
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  expect(screen.getByTestId("clause-choice-exclude_listed_providers")).toHaveTextContent("paragraph 3");
  expect(screen.getByTestId("clause-choice-exclude_listed_providers-include")).not.toBeChecked();
  expect(screen.getByTestId("clause-choice-exclude_listed_providers-leave-out")).not.toBeChecked();
  fillEveryBlank();
  await new Promise((r) => setTimeout(r, 500));
  expect(api.post).not.toHaveBeenCalled();                                     // paragraph 3 is not answered yet
  expect(screen.getByTestId("emergency-care-clause-incomplete")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("clause-choice-exclude_listed_providers-include"));
  const chosen = { ...BLANKS, exclude_listed_providers: true };
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", chosen));
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause",
    { ...chosen, based_on: { party: "barn", party_id: "b1", version: 0 } }));
  const form = { ...formFrom(BLANKS), exclude_listed_providers: null };
  expect(blanksFrom(form, "barn", true)).toBeNull();
  expect(blanksFrom({ ...form, exclude_listed_providers: false }, "barn", true)).toEqual(BLANKS);
  expect(choicesFor(true).map((c) => c.key)).toEqual(["alternate_contact", "exclude_listed_providers", ...CLAUSE_CHOICES.slice(1).map((c) => c.key)]);
  expect(choicesFor(false)).toBe(CLAUSE_CHOICES);
});

test("a version saved with \"not listed as excluded\" while the lists were on says what saving again would change", async () => {
  const kept = { ...CURRENT, blanks: { ...BLANKS, exclude_listed_providers: true } };
  api.get.mockResolvedValue({ data: MINE({ current: kept }) });
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  expect(await screen.findByTestId("emergency-care-clause-exclude-dropped")).toHaveTextContent(
    "Your current version says another vet may be called only if not listed as excluded. Saving a new version leaves that out");
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/preview", BLANKS));
  cleanup();
  api.get.mockResolvedValue({ data: MINE({ exclude_choice_offered: true, current: kept }) });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-current");
  expect(screen.getByTestId("clause-choice-exclude_listed_providers-include")).toBeChecked();
  expect(screen.queryByTestId("emergency-care-clause-exclude-dropped")).toBeNull();
});

test.each([["nothing waiting", { data: { to_approve: [] } }], ["switched off", null]])("the card shows nothing with %s", async (_name, answer) => {
  if (answer) api.get.mockResolvedValue(answer); else api.get.mockRejectedValue(refused(404, "Not Found"));
  const { container } = render(<EmergencyCareClauseApprovals />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/emergency-care-clause/to-approve"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});


// ------------------------------------------------------------------ before the switch goes on

const deferred = () => { let resolve, reject; const promise = new Promise((y, n) => { resolve = y; reject = n; }); return { promise, resolve, reject }; };

test("a save names the version the page was opened on", async () => {
  api.get.mockResolvedValue({ data: MINE({ current: CURRENT }) });
  api.post.mockImplementation(async (url, body) => (url.endsWith("/preview") ? { data: PREVIEW }
    : { data: MINE({ current: { ...CURRENT, id: "v2", version: 2, blanks: withoutBasedOn(body) } }) }));
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.change(screen.getByTestId("clause-reimbursement-days"), { target: { value: "14" } });
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-save")).toBeEnabled());
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause",
    { ...BLANKS, reimbursement_days: 14, based_on: { party: "barn", party_id: "b1", version: 1 } }));
});

test.each([["clause_saved_since", "Load the Current Version"], ["clause_party_changed", "Reload"]])(
  "a save refused as %s says so, saves nothing more until the clause is loaded again, then shows what is current", async (code, button) => {
    const newer = { ...CURRENT, id: "v2", version: 2, blanks: { ...BLANKS, reimbursement_days: 7 }, created_by_name: "Bea Owner" };
    api.get.mockResolvedValueOnce({ data: MINE() }).mockResolvedValueOnce({ data: MINE({ current: newer }) });
    api.post.mockImplementation(async (url) => { if (url.endsWith("/preview")) return { data: PREVIEW };
      throw refused(409, { code, message: `Refused: ${code}` }); });
    render(<EmergencyCareClause />);
    await screen.findByTestId("emergency-care-clause-incomplete");
    fillEveryBlank();
    await screen.findByTestId("emergency-care-clause-preview");
    fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
    const stale = await screen.findByTestId("emergency-care-clause-stale");
    expect(stale).toHaveTextContent(`Refused: ${code}`);
    expect(screen.getByTestId("emergency-care-clause-save")).toBeDisabled();
    fireEvent.click(within(stale).getByText(button));
    expect(await screen.findByTestId("emergency-care-clause-current")).toHaveTextContent("Version 2");
    expect(screen.getByTestId("clause-reimbursement-days")).toHaveValue("7");
    expect(screen.queryByTestId("emergency-care-clause-stale")).toBeNull();
  });

test("a preview that failed can be asked for again", async () => {
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockRejectedValueOnce(Object.assign(new Error("offline"), { request: {} })).mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  const failed = await screen.findByTestId("emergency-care-clause-preview-error");
  fireEvent.click(within(failed.parentElement).getByTestId("emergency-care-clause-preview-retry"));
  expect(await screen.findByTestId("emergency-care-clause-preview")).toHaveTextContent("1. Owner's instructions.");
  expect(api.post.mock.calls.filter(([url]) => url.endsWith("/preview"))).toHaveLength(2);
});

test("the answers can't change while a save is on its way", async () => {
  const saving = deferred();
  api.get.mockResolvedValue({ data: MINE() });
  api.post.mockImplementation((url) => (url.endsWith("/preview") ? Promise.resolve({ data: PREVIEW }) : saving.promise));
  render(<EmergencyCareClause />);
  await screen.findByTestId("emergency-care-clause-incomplete");
  fillEveryBlank();
  await screen.findByTestId("emergency-care-clause-preview");
  fireEvent.click(screen.getByTestId("emergency-care-clause-save"));
  await waitFor(() => expect(screen.getByTestId("clause-reimbursement-days")).toBeDisabled());
  for (const id of ["clause-default-approval-limit", "clause-approver-owner", "clause-choice-printed_copy-include"]) {
    expect(screen.getByTestId(id)).toBeDisabled();
  }
  saving.resolve({ data: MINE({ current: { ...CURRENT } }) });
  await waitFor(() => expect(screen.getByTestId("clause-reimbursement-days")).toBeEnabled());
});

const TRAINER_V = WAITING[1];
const switchDialogsWhileApproving = async () => {
  const first = deferred();
  api.get.mockResolvedValue({ data: { to_approve: WAITING } });
  api.post.mockImplementation((url) => (url.includes("/v1/") ? first.promise : new Promise(() => {})));
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/v1/approve", expect.anything()));
  fireEvent.click(screen.getByTestId("emergency-care-clause-close"));
  fireEvent.click(screen.getByTestId(`emergency-care-clause-read-${TRAINER_V.id}`));
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-text")).toHaveTextContent("1. Trainer words."));
  return first;
};

test("an approval that answers after its dialog was closed leaves the dialog opened since as it is", async () => {
  const first = await switchDialogsWhileApproving();
  expect(screen.getByTestId("emergency-care-clause-approve")).toHaveTextContent("Approve");
  fireEvent.click(screen.getByTestId("emergency-care-clause-box"));
  first.resolve({ data: { to_approve: [TRAINER_V] } });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("You approved Meadow Barn's emergency care clause."));
  expect(screen.getByTestId("emergency-care-clause-text")).toHaveTextContent("1. Trainer words.");
  expect(screen.getByTestId("emergency-care-clause-box")).toBeChecked();
  expect(screen.queryByTestId("emergency-care-clause-waiting-v1")).toBeNull();
});

test.each([["changed", refused(409, { code: "clause_changed", message: "changed" }), CLAUSE_CHANGED],
  ["unconfirmed", Object.assign(new Error("offline"), { request: {} }), APPROVAL_UNCONFIRMED],
  ["refused", refused(403, "You can't approve this clause."), "You can't approve this clause."]])(
  "an approval refused as %s after its dialog was closed says so in a toast, and doesn't touch the dialog opened since",
  async (_name, failure, words) => {
    const first = await switchDialogsWhileApproving();
    first.reject(failure);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(`Meadow Barn's emergency care clause: ${words}`));
    await waitFor(() => expect(screen.getByTestId("emergency-care-clause-approve")).toHaveTextContent("Approve"));
    expect(screen.getByTestId("emergency-care-clause-text")).toHaveTextContent("1. Trainer words.");
    expect(screen.queryByTestId("emergency-care-clause-error")).toBeNull();
  });

test("a refusal for an approval whose dialog was closed is a toast that names the child", async () => {
  const first = deferred();
  api.get.mockResolvedValue({ data: { to_approve: FOR_KIDS } });
  api.post.mockImplementation(() => first.promise);
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1-for-k2"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  fireEvent.click(screen.getByTestId("emergency-care-clause-close"));
  first.reject(refused(404, "There is no emergency care clause here for you to approve"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "Meadow Barn's emergency care clause for Kit Two: There is no emergency care clause here for you to approve"));
  expect(screen.queryByTestId("emergency-care-clause-dialog")).toBeNull();
});


// ------------------------------------------------------------------ a guardian approves for each child

const FOR_KIDS = [{ ...CURRENT, for_user_id: "k1", for_self: false, for_name: "Kit One" },
  { ...CURRENT, for_user_id: "k2", for_self: false, for_name: "Kit Two" }];

test("a guardian is asked once for each child, and approves for the child named", async () => {
  api.get.mockResolvedValue({ data: { to_approve: FOR_KIDS } });
  api.post.mockResolvedValue({ data: { to_approve: [FOR_KIDS[0]] } });
  render(<EmergencyCareClauseApprovals />);
  expect(await screen.findByTestId("emergency-care-clause-waiting-v1-for-k1")).toHaveTextContent("Meadow Barn, version 1, for Kit One");
  expect(screen.getByTestId("emergency-care-clause-waiting-v1-for-k2")).toHaveTextContent("Meadow Barn, version 1, for Kit Two");
  fireEvent.click(screen.getByTestId("emergency-care-clause-read-v1-for-k2"));
  expect(await screen.findByTestId("emergency-care-clause-for")).toHaveTextContent("You are approving this for Kit Two.");
  fireEvent.click(screen.getByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/emergency-care-clause/v1/approve",
    { sha256: CURRENT.sha256, agreed: true, for_user_id: "k2" }));
  await waitFor(() => expect(screen.queryByTestId("emergency-care-clause-dialog")).toBeNull());
  expect(toast.success).toHaveBeenCalledWith("You approved Meadow Barn's emergency care clause for Kit Two.");
  expect(screen.queryByTestId("emergency-care-clause-waiting-v1-for-k2")).toBeNull();
  expect(screen.getByTestId("emergency-care-clause-waiting-v1-for-k1")).toBeInTheDocument();
});

test("a clause changed while a guardian approved for one child is opened again for that child", async () => {
  const changed = { ...FOR_KIDS[1], id: "v2", version: 2, paragraphs: ["1. The new words."], sha256: "c".repeat(64) };
  api.get.mockResolvedValueOnce({ data: { to_approve: FOR_KIDS } })
    .mockResolvedValueOnce({ data: { to_approve: [{ ...changed, for_user_id: "k1", for_name: "Kit One" }, changed] } });
  api.post.mockRejectedValue(refused(409, { code: "clause_changed", message: "changed" }));
  render(<EmergencyCareClauseApprovals />);
  fireEvent.click(await screen.findByTestId("emergency-care-clause-read-v1-for-k2"));
  fireEvent.click(await screen.findByTestId("emergency-care-clause-box"));
  fireEvent.click(screen.getByTestId("emergency-care-clause-approve"));
  await waitFor(() => expect(screen.getByTestId("emergency-care-clause-text")).toHaveTextContent("1. The new words."));
  expect(screen.getByTestId("emergency-care-clause-for")).toHaveTextContent("You are approving this for Kit Two.");
});

test("the barn sees who approved for a child", async () => {
  api.get.mockResolvedValue({ data: MINE({ current: CURRENT, approvals: [
    { user_id: "k1", user_name: "Kit One", approved_by_name: "Gina Guardian", on_behalf: true, approved_at: "2026-12-18" },
    { user_id: "u1", user_name: "Olive Owner", approved_by_name: "Olive Owner", on_behalf: false, approved_at: "2026-12-19" }] }) });
  api.post.mockResolvedValue({ data: PREVIEW });
  render(<EmergencyCareClause />);
  const list = await screen.findByTestId("emergency-care-clause-approvals");
  expect([...list.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
    "Gina Guardian approved it for Kit One 2026-12-18", "Olive Owner approved it 2026-12-19"]);
});
