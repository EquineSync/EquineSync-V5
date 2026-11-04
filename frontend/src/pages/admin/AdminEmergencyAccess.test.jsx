import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminEmergencyAccess from "./AdminEmergencyAccess";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import { api } from "../../lib/api";
import { toast } from "sonner";
import { canSeeAdminSection } from "../../lib/permissions";

let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const BASE = "/admin/break-glass/grants";
const SOON = "2099-01-01T01:00:00+00:00";
const open = { id: "g-open", barn_id: "b1", barn_name: "Willow", reason: "Colic at night", status: "open", expires_at: SOON,
  operator_user_id: "me", review_status: "pending", review_due_at: SOON, reads: 2 };
const closed = { ...open, id: "g-closed", status: "closed", closed_at: "2026-11-01T01:00:00+00:00" };
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Confirm" } } };
const draft = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() };

const serve = (items, failure) => api.get.mockImplementation((url) => {
  if (url !== BASE) return Promise.resolve({ data: { source_version: "source" } });
  return failure ? Promise.reject(failure) : Promise.resolve({ data: { items } });
});
const show = () => render(<MemoryRouter><AdminEmergencyAccess /></MemoryRouter>);
const fill = (barn, reason) => {
  fireEvent.change(screen.getByTestId("emergency-access-barn"), { target: { value: barn } });
  fireEvent.change(screen.getByTestId("emergency-access-reason"), { target: { value: reason } });
};

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "me", platform_role: "super_admin" };
  useProtectedDraft.mockImplementation(() => draft);
  serve([]);
});

test("a super admin opens access for one barn with a reason, and the list refreshes", async () => {
  api.post.mockResolvedValue({ data: open });
  show();
  await screen.findByTestId("emergency-access-submit");
  fill(" b1 ", "Colic at night");
  serve([open]);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await screen.findByTestId("emergency-grant-g-open");
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe(BASE);
  expect(body).toEqual({ barn_id: "b1", reason: "Colic at night" });
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("");
});

test("a step-up refusal keeps what was typed, says what to do, and sends nothing again", async () => {
  api.post.mockRejectedValue(stepUp);
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  expect(await screen.findByTestId("emergency-access-notice")).toHaveTextContent("Nothing was opened yet");
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(toast.error).not.toHaveBeenCalled();
});

test("a refusal from the server shows its words and keeps what was typed", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have open emergency access." } } });
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("You already have open emergency access."));
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
});

test.each([["", "Colic at night"], ["b1", "abc"]])("nothing is sent without a barn and a reason (%s, %s)", async (barn, reason) => {
  show();
  await screen.findByTestId("emergency-access-submit");
  fill(barn, reason);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(api.post).not.toHaveBeenCalled();
});

test("only the operator who opened a grant can close it", async () => {
  serve([open, { ...open, id: "g-theirs", operator_user_id: "someone-else" }]);
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("emergency-close-g-open"));
  await waitFor(() => expect(api.post.mock.calls[0][0]).toBe(`${BASE}/g-open/close`));
  expect(screen.queryByTestId("emergency-close-g-theirs")).toBeNull();
});

test("a closed grant is reviewed with a summary, and a short one isn't sent", async () => {
  serve([closed]);
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "short" } });
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "Read the colic notes for the vet" } });
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe(`${BASE}/g-closed/review`);
  expect(api.post.mock.calls[0][1]).toEqual({ summary: "Read the colic notes for the vet" });
});

test("an open grant and a reviewed one offer no review, and an overdue one says so", async () => {
  serve([open, { ...closed, id: "g-done", review_status: "reviewed", review_summary: "Checked the feed plan" },
    { ...closed, id: "g-late", review_due_at: "2026-01-01T00:00:00+00:00" }]);
  show();
  expect(await screen.findByTestId("emergency-grant-g-late")).toHaveTextContent("Review overdue");
  expect(screen.queryByTestId("emergency-review-g-open")).toBeNull();
  expect(screen.queryByTestId("emergency-review-g-done")).toBeNull();
  expect(screen.getByTestId("emergency-grant-g-done")).toHaveTextContent("Checked the feed plan");
});

test.each([[404, "emergency-access-off"], [403, "emergency-access-denied"], [500, "emergency-access-error"]])(
  "a %s shows no form and says why", async (status, testId) => {
    serve([], { response: { status } });
    show();
    expect(await screen.findByTestId(testId)).toBeInTheDocument();
    expect(screen.queryByTestId("emergency-access-submit")).toBeNull();
  });

test("the section is for a super admin only", () => {
  expect(canSeeAdminSection({ platform_role: "super_admin" }, "emergency_access")).toBe(true);
  for (const role of ["platform_admin", "support_admin", "billing_admin", "read_only_auditor"]) {
    expect(canSeeAdminSection({ platform_role: role }, "emergency_access")).toBe(false);
  }
});
