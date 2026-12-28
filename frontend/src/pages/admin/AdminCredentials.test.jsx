// FF-27-R002: the reviewer's queue, against the shapes GET and POST
// /admin/provider-credentials return (core.provider_credentials.reviewer_view).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminCredentials, { decisionBody } from "./AdminCredentials";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));

const claim = (over = {}) => ({
  id: "cred-1", kind: "farrier_certification", credential_label: "Journeyman farrier", issuer: "AFA", jurisdiction: "KY",
  license_number: "F-100", status: "pending_review", effective_status: "pending", claimed_expires_at: null, expires_at: null,
  restrictions: [], revision: 3, created_at: "2026-11-04T10:00:00+00:00", provider: { id: "p1", full_name: "Pat Farrier", email: "pat@example.com" },
  ...over,
});
const serve = (detail, list = [claim()]) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("provider-credentials") ? { items: list, count: list.length } : { can_decide: true, ...detail, related: detail.related || [] } }));
const open = async () => { fireEvent.click(await screen.findByTestId("admin-credential-row-cred-1")); await screen.findByTestId("admin-credential-review-cred-1"); };
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const SOURCE = "Where you checked, such as the authority's website (the provider sees this)";
const RESTRICTIONS = /^Restrictions, one per line/;

beforeEach(() => { jest.clearAllMocks(); });

test("says the feature is off on 404 instead of an empty queue", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<AdminCredentials />);
  expect(await screen.findByTestId("admin-credentials-off")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-credentials-empty")).toBeNull();
});

test("a refused reader sees the reason", async () => {
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: "Platform role required" } } });
  render(<AdminCredentials />);
  expect(await screen.findByTestId("admin-credentials-error")).toHaveTextContent("Platform role required");
});

test("lists the queue by status and shows who, what and the number", async () => {
  serve(claim());
  render(<AdminCredentials />);
  const row = await screen.findByTestId("admin-credential-row-cred-1");
  expect(row).toHaveTextContent("Pat Farrier");
  expect(row).toHaveTextContent("Journeyman farrier · Farrier certification");
  expect(api.get).toHaveBeenCalledWith("/admin/provider-credentials", { params: { status: "pending_review" } });
  fireEvent.change(screen.getByTestId("admin-credentials-filter"), { target: { value: "verified" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/admin/provider-credentials", { params: { status: "verified" } }));
  await open();
  expect(screen.getByTestId("admin-credential-review-cred-1")).toHaveTextContent("F-100");
});

test("offers only the decisions the status allows", async () => {
  serve(claim({ status: "verified", effective_status: "verified" }));
  render(<AdminCredentials />);
  await open();
  for (const action of ["restrict", "suspend", "revoke"]) expect(screen.getByTestId(`admin-credential-action-${action}`)).toBeInTheDocument();
  for (const action of ["verify", "reject", "reinstate"]) expect(screen.queryByTestId(`admin-credential-action-${action}`)).toBeNull();
});

test("a support admin reads the credential but is offered no decision (Q24-1)", async () => {
  serve(claim({ can_decide: false }));
  render(<AdminCredentials />);
  await open();
  for (const action of ["verify", "reject"]) expect(screen.queryByTestId(`admin-credential-action-${action}`)).toBeNull();
  expect(screen.getByTestId("admin-credential-read-only")).toHaveTextContent(
    "You can read this credential. Only a platform admin or a super admin decides it, and never their own.");
  expect(screen.getByTestId("admin-credential-review-cred-1")).toHaveTextContent("F-100");   // the detail still reads
  expect(screen.queryByText("No further decisions can be made on this credential.")).toBeNull();
});

test.each([true, false])("a credential with no decisions left says so, whoever reads it (can_decide %s)", async (canDecide) => {
  serve(claim({ status: "revoked", effective_status: "revoked", can_decide: canDecide }));
  render(<AdminCredentials />);
  await open();
  expect(screen.getByText("No further decisions can be made on this credential.")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-credential-read-only")).toBeNull();
});

test("verifying needs the full manual check and sends the revision it was shown", async () => {
  serve(claim());
  api.post.mockResolvedValue({ data: claim({ status: "verified" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-verify"));
  const save = screen.getByTestId("admin-credential-save");
  expect(save).toBeDisabled();
  fill(SOURCE, " https://board.example/lookup ");
  fill("Status the authority showed", " Active ");
  expect(save).toBeDisabled();                                  // no identity match, no expiry
  fireEvent.click(screen.getByLabelText("The name on the record matches this provider"));
  expect(save).toBeDisabled();
  fill("Expiry the authority showed", "2027-06-30");
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/decision", {
    action: "verify", expected_revision: 3, source: "https://board.example/lookup", authority_status_seen: "Active",
    identity_match: true, evidence_note: null, no_expiry_confirmed: false, expires_at: "2027-06-30", restrictions: [],
  }));
});

test("a rejection needs a reason and sends nothing from the check fields", async () => {
  serve(claim());
  api.post.mockResolvedValue({ data: claim({ status: "rejected" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-reject"));
  expect(screen.getByTestId("admin-credential-save")).toBeDisabled();
  fill("Reason (the provider sees this)", " No such license ");
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/decision", { action: "reject", expected_revision: 3, reason: "No such license" }));
});

test("changing restrictions starts from the list on record, so nothing is lost by accident", async () => {
  serve(claim({ status: "verified", effective_status: "verified_restricted", restrictions: ["No controlled substances"] }));
  api.post.mockResolvedValue({ data: claim({ status: "verified" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-restrict"));
  expect(screen.getByLabelText(RESTRICTIONS)).toHaveValue("No controlled substances");
  fill(RESTRICTIONS, "No controlled substances\nEquine only");
  fill("Reason (the provider sees this)", "Board order");
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/decision", {
    action: "restrict", expected_revision: 3, reason: "Board order", restrictions: ["No controlled substances", "Equine only"],
  }));
});

test("reinstating starts from the recorded expiry and restrictions", async () => {
  serve(claim({ status: "suspended", effective_status: "suspended", expires_at: "2027-06-30T23:59:59.999999+00:00", restrictions: ["Equine only"] }));
  api.post.mockResolvedValue({ data: claim({ status: "verified" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-reinstate"));
  expect(screen.getByLabelText("Expiry the authority showed")).toHaveValue("2027-06-30");
  fill(SOURCE, "https://board.example/lookup");
  fill("Status the authority showed", "Active");
  fireEvent.click(screen.getByLabelText("The name on the record matches this provider"));
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  await waitFor(() => expect(api.post.mock.calls[0][1]).toMatchObject({ action: "reinstate", expires_at: "2027-06-30", restrictions: ["Equine only"] }));
});

test("a renewal starts from the expired credential's restrictions; emptying them sends an empty list", async () => {
  serve(claim({ renewal_of: ["old-1"], prior_restrictions: ["Equine only"] }));
  render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-renewal")).toHaveTextContent("Equine only");
  fireEvent.click(screen.getByTestId("admin-credential-action-verify"));
  expect(screen.getByLabelText(RESTRICTIONS)).toHaveValue("Equine only");
  fill(RESTRICTIONS, "");
  const form = { action: "verify", source: "s", authority_status_seen: "Active", identity_match: true, expires_at: "", no_expiry_confirmed: true, restrictions: "", evidence_note: "", reason: "" };
  expect(decisionBody(form, 1).restrictions).toEqual([]);
});

test("the step-up refusal keeps what was typed and says what to do", async () => {
  serve(claim());
  api.post.mockRejectedValueOnce({ response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-reject"));
  fill("Reason (the provider sees this)", "No such license");
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  expect(await screen.findByTestId("admin-credential-notice")).toHaveTextContent("authenticator code");
  expect(screen.getByLabelText("Reason (the provider sees this)")).toHaveValue("No such license");
});

test("a claim that changed is reloaded, shows why, and needs reviewing again", async () => {
  serve(claim());
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This credential changed since you loaded it. Reload and review again." } } });
  render(<AdminCredentials />);
  await open();
  const reads = api.get.mock.calls.length;
  fireEvent.click(screen.getByTestId("admin-credential-action-reject"));
  fill("Reason (the provider sees this)", "No such license");
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  expect(await screen.findByTestId("admin-credential-notice")).toHaveTextContent("changed since you loaded it");
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads));
  expect(screen.queryByTestId("admin-credential-save")).toBeNull();     // no one-click resend of the old answer
});

test("a slow reply for the previous filter never fills the list", async () => {
  // Answers by URL and filter, not by call order: the page's provider directory section reads its own queue too.
  let slow;
  api.get.mockImplementation((url, config) => {
    if (url !== "/admin/provider-credentials") return Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
    if (config?.params?.status === "verified") return Promise.resolve({ data: { items: [claim({ id: "cred-2", credential_label: "Verified one" })], count: 1 } });
    return new Promise((resolve) => { slow = resolve; });
  });
  render(<AdminCredentials />);
  fireEvent.change(screen.getByTestId("admin-credentials-filter"), { target: { value: "verified" } });
  await screen.findByTestId("admin-credential-row-cred-2");
  slow({ data: { items: [claim()], count: 1 } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByTestId("admin-credential-row-cred-2")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-credential-row-cred-1")).toBeNull();
});

test("a decision that lands after a filter change reloads the current filter", async () => {
  serve(claim());
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-reject"));
  fill("Reason (the provider sees this)", "No such license");
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  fireEvent.change(screen.getByTestId("admin-credentials-filter"), { target: { value: "verified" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/admin/provider-credentials", { params: { status: "verified" } }));
  finish({ data: claim({ status: "rejected" }) });
  await new Promise((resolve) => setTimeout(resolve, 0));
  const lists = api.get.mock.calls.filter(([url]) => url === "/admin/provider-credentials");
  expect(lists[lists.length - 1][1]).toEqual({ params: { status: "verified" } });
});

test("no expiry sends no date", () => {
  const form = { action: "verify", source: "s", authority_status_seen: "Active", identity_match: true, expires_at: "2027-01-01", no_expiry_confirmed: true, restrictions: "", evidence_note: "", reason: "" };
  const body = decisionBody(form, 1);
  expect(body).not.toHaveProperty("expires_at");
  expect(body.no_expiry_confirmed).toBe(true);
});

test("the queue shows each waiting claim's age, and Overdue in words (Q24-2)", async () => {
  serve(claim(), [claim({ working_days_waiting: 5, overdue: true, waiting_since: "2026-11-04T10:00:00+00:00" }),
                  claim({ id: "cred-2", working_days_waiting: 1, overdue: false }),
                  claim({ id: "cred-4", working_days_waiting: 0, overdue: false }),
                  claim({ id: "cred-3", status: "verified", effective_status: "verified", working_days_waiting: null, overdue: false })]);
  render(<AdminCredentials />);
  expect(await screen.findByTestId("admin-credential-age-cred-1")).toHaveTextContent("Overdue · Waiting 5 working days");
  expect(screen.getByTestId("admin-credential-age-cred-2")).toHaveTextContent("Waiting 1 working day");
  expect(screen.getByTestId("admin-credential-age-cred-2")).not.toHaveTextContent("Overdue");
  expect(screen.queryByTestId("admin-credential-age-cred-3")).toBeNull();
  expect(screen.getByTestId("admin-credential-age-cred-4")).toHaveTextContent("Waiting less than a working day");
});

// Q24-3: one answer to a decline, a different decider, and the super admin's reopen.
const REOPEN_WHY = /^Why you are reopening it/;

test("an answered claim shows the provider's answer", async () => {
  serve({ ...claim(), answer: { at: "2026-11-20T10:00:00+00:00", evidence: "The board reissued it under my married name.", source: "https://board.example.invalid/lookup" }, decline_state: "answered", decide_blocked: null });
  render(<AdminCredentials />);
  await open();
  const shown = screen.getByTestId("admin-credential-answer");
  expect(shown).toHaveTextContent("The provider's answer to a decline, date:2026-11-20T10:00:00+00:00");
  expect(shown).toHaveTextContent("The board reissued it under my married name.");
  expect(shown).toHaveTextContent("Where to check: https://board.example.invalid/lookup");
  expect(screen.getByTestId("admin-credential-action-verify")).toBeInTheDocument();
});

test("a deleted account's kept record says so, and offers no decision", async () => {
  serve({ ...claim({ status: "verified", effective_status: "verified" }), account_deleted: true, provider_deleted_at: "2026-11-20T10:00:00+00:00", can_decide: false, decide_blocked: "account_deleted", can_reopen: false });
  render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-account-deleted")).toHaveTextContent("This provider's account was deleted on date:2026-11-20T10:00:00+00:00. The record of the check is kept for at least seven years from then. It can't be decided or reopened.");
  expect(screen.queryByTestId("admin-credential-read-only")).toBeNull();
  expect(screen.queryByTestId("admin-credential-action-suspend")).toBeNull();
  expect(screen.queryByTestId("admin-credential-reopen")).toBeNull();
});

test("a kept record with its label removed is listed by its kind alone", async () => {
  const kept = { ...claim({ status: "withdrawn", effective_status: "withdrawn" }), account_deleted: true, can_decide: false, decide_blocked: "account_deleted" };
  for (const gone of ["credential_label", "restrictions", "expires_at", "claimed_expires_at", "verification"]) delete kept[gone];
  serve(kept, [kept]);
  render(<AdminCredentials />);
  const row = await screen.findByTestId("admin-credential-row-cred-1");
  expect(row).toHaveTextContent("Farrier certification");
  expect(row).not.toHaveTextContent("undefined");
  expect(row).not.toHaveTextContent("· Farrier certification");
  await open();   // the detail of a cut record renders with those fields gone
  expect(screen.getByTestId("admin-credential-account-deleted")).toBeInTheDocument();
});

test("a living account's record carries no such line", async () => {
  serve(claim());
  render(<AdminCredentials />);
  await open();
  expect(screen.queryByTestId("admin-credential-account-deleted")).toBeNull();
});

test("whoever declined it is told another admin decides the answer, and is offered no decision", async () => {
  serve({ ...claim(), can_decide: false, decide_blocked: "own_decline", decline_state: "answered", answer: { evidence: "New evidence" } });
  render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-own-decline")).toHaveTextContent("This is the provider's answer to your own decline. Another platform admin or a super admin decides it.");
  expect(screen.queryByTestId("admin-credential-read-only")).toBeNull();
  expect(screen.queryByTestId("admin-credential-action-verify")).toBeNull();
});

test("a decline says whether the provider can still answer it, or that it is final", async () => {
  serve({ ...claim({ status: "rejected", effective_status: "rejected" }), decline_state: "answerable", can_reopen: false }, [claim({ status: "rejected", effective_status: "rejected" })]);
  const { unmount } = render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-answerable")).toHaveTextContent("The provider can answer this decline once, with new evidence.");
  expect(screen.queryByTestId("admin-credential-reopen")).toBeNull();
  unmount();
  serve({ ...claim({ status: "rejected", effective_status: "rejected" }), decline_state: "final", can_reopen: false }, [claim({ status: "rejected", effective_status: "rejected" })]);
  render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-final")).toHaveTextContent("Only a super admin can reopen it");
  expect(screen.queryByTestId("admin-credential-reopen")).toBeNull();
});

test("a super admin reopens a final decline with a reason of at least 10 characters", async () => {
  serve({ ...claim({ status: "rejected", effective_status: "rejected" }), revision: 4, decline_state: "final", can_reopen: true }, [claim({ status: "rejected", effective_status: "rejected" })]);
  api.post.mockResolvedValue({ data: {} });
  render(<AdminCredentials />);
  await open();
  const save = screen.getByTestId("admin-credential-reopen-save");
  fill(REOPEN_WHY, "too short");
  expect(save).toBeDisabled();
  fill(REOPEN_WHY, "  The board corrected its register.  ");
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/reopen", { reason: "The board corrected its register.", expected_revision: 4 }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Reopened. It is waiting for review again."));
});

test("a reopen that needs the step-up keeps the reason and says what to do", async () => {
  serve({ ...claim({ status: "rejected", effective_status: "rejected" }), decline_state: "final", can_reopen: true }, [claim({ status: "rejected", effective_status: "rejected" })]);
  api.post.mockRejectedValue({ response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "step_up_required" } } });
  render(<AdminCredentials />);
  await open();
  fill(REOPEN_WHY, "The board corrected its register.");
  fireEvent.click(screen.getByTestId("admin-credential-reopen-save"));
  expect(await screen.findByTestId("admin-credential-notice")).toHaveTextContent("press Reopen again");
  expect(screen.getByLabelText(REOPEN_WHY)).toHaveValue("The board corrected its register.");
});

test("a reopen refused because the credential changed clears the reason and shows why", async () => {
  serve({ ...claim({ status: "rejected", effective_status: "rejected" }), decline_state: "final", can_reopen: true }, [claim({ status: "rejected", effective_status: "rejected" })]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This credential changed since you loaded it. Reload and review again." } } });
  render(<AdminCredentials />);
  await open();
  fill(REOPEN_WHY, "The board corrected its register.");
  fireEvent.click(screen.getByTestId("admin-credential-reopen-save"));
  expect(await screen.findByTestId("admin-credential-notice")).toHaveTextContent("This credential changed since you loaded it.");
  await waitFor(() => expect(screen.getByLabelText(REOPEN_WHY)).toHaveValue(""));
});


// FF-02-R003 (a): a claim a sign-up made names no licensing authority. The review says so, and the reviewer records it
// when deciding: it is needed to verify, and sent with the decision.
const signupClaim = (over = {}) => claim({ issuer: null, source: "signup", ...over });

test("a sign-up claim says its licensing authority was not given", async () => {
  serve(signupClaim(), [signupClaim()]);
  render(<AdminCredentials />);
  await open();
  expect(screen.getByTestId("admin-credential-review-cred-1")).toHaveTextContent("Not given at sign-up");
});

test("verifying a sign-up claim needs the licensing authority, and sends it", async () => {
  serve(signupClaim(), [signupClaim()]);
  api.post.mockResolvedValue({ data: signupClaim({ status: "verified", issuer: "AFA" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-verify"));
  const save = screen.getByTestId("admin-credential-save");
  fill(SOURCE, "https://board.example/lookup");
  fill("Status the authority showed", "Active");
  fireEvent.click(screen.getByLabelText("The name on the record matches this provider"));
  fill("Expiry the authority showed", "2027-06-30");
  expect(save).toBeDisabled();                                  // no licensing authority yet
  fill("Licensing authority", " American Farrier's Association ");
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/decision", {
    action: "verify", expected_revision: 3, issuer: "American Farrier's Association",
    source: "https://board.example/lookup", authority_status_seen: "Active", identity_match: true, evidence_note: null,
    no_expiry_confirmed: false, expires_at: "2027-06-30", restrictions: [],
  }));
});

test("a decline of a sign-up claim may record the licensing authority, and needs it no more than a reason", async () => {
  serve(signupClaim(), [signupClaim()]);
  api.post.mockResolvedValue({ data: signupClaim({ status: "rejected" }) });
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-reject"));
  fill("Reason (the provider sees this)", "No such licence on the register.");
  expect(screen.getByTestId("admin-credential-save")).toBeEnabled();
  fireEvent.click(screen.getByTestId("admin-credential-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-credentials/cred-1/decision", {
    action: "reject", expected_revision: 3, reason: "No such licence on the register.",
  }));
});

test("a claim that names its licensing authority asks for none", async () => {
  serve(claim());
  render(<AdminCredentials />);
  await open();
  fireEvent.click(screen.getByTestId("admin-credential-action-verify"));
  expect(screen.queryByTestId("admin-credential-issuer")).toBeNull();
  expect(screen.getByTestId("admin-credential-review-cred-1")).not.toHaveTextContent("Not given at sign-up");
});
