// FF-27-R002: the reviewer's queue, against the shapes GET and POST
// /admin/provider-credentials return (core.provider_credentials.reviewer_view).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminCredentials, { decisionBody } from "./AdminCredentials";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));

const claim = (over = {}) => ({
  id: "cred-1", kind: "farrier_certification", credential_label: "Journeyman farrier", issuer: "AFA", jurisdiction: "KY",
  license_number: "F-100", status: "pending_review", effective_status: "pending", claimed_expires_at: null, expires_at: null,
  restrictions: [], revision: 3, created_at: "2026-11-04T10:00:00+00:00", provider: { id: "p1", full_name: "Pat Farrier", email: "pat@example.com" },
  ...over,
});
const serve = (detail, list = [claim()]) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("provider-credentials") ? { items: list, count: list.length } : { ...detail, related: detail.related || [] } }));
const open = async () => { fireEvent.click(await screen.findByTestId("admin-credential-row-cred-1")); await screen.findByTestId("admin-credential-review-cred-1"); };
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const SOURCE = "Where you checked (the authority's site or the person you spoke to)";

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
    identity_match: true, evidence_note: null, no_expiry_confirmed: false, expires_at: "2027-06-30",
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

test("a claim that changed is reloaded, and the server's reason is shown", async () => {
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
});

test("the decision body leaves carried restrictions alone unless changed or cleared", () => {
  const form = { action: "verify", source: "s", authority_status_seen: "Active", identity_match: true, expires_at: "2027-01-01", no_expiry_confirmed: false, restrictions: "", clear_restrictions: false, evidence_note: "", reason: "" };
  expect(decisionBody(form, 1)).not.toHaveProperty("restrictions");            // the server carries them forward
  expect(decisionBody({ ...form, clear_restrictions: true }, 1).restrictions).toEqual([]);
  expect(decisionBody({ ...form, restrictions: "Equine only, No surgery" }, 1).restrictions).toEqual(["Equine only", "No surgery"]);
  const none = decisionBody({ ...form, expires_at: "2027-01-01", no_expiry_confirmed: true }, 1);
  expect(none).not.toHaveProperty("expires_at");
  expect(none.no_expiry_confirmed).toBe(true);
});
