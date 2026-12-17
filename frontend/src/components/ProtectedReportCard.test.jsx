// G1 WS-E (HLF-115): a groom opens a protected report; a lead closes one with an outcome.
import React from "react";
const mockAccessExecute = jest.fn();
let mockUnmountAfterCompletion = false;
const mockAccessForms = {};
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockAccessForms[options.name] = options;
  return { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, read: require("../lib/api").api.get,
    guardLeave: action => action(), execute: async (action, data) => { const result = await mockAccessExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return mockUnmountAfterCompletion ? null : result; }
  };
} }));
beforeEach(() => { mockUnmountAfterCompletion = false; mockAccessExecute.mockReset(); mockAccessExecute.mockResolvedValue({ data: { ok: true } }); });

import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import ProtectedReportCard from "./ProtectedReportCard";

function mockLoads(reports) {
  api.get.mockImplementation((url) => {
    if (url === "/safeguarding/reports") return Promise.resolve({ data: { ...reports } });
    if (url === "/student-profiles") return Promise.resolve({ data: [{ id: "s1", full_name: "Tina Teen" }] });
    if (url === "/student-profiles/s1/guardian-links") return Promise.resolve({ data: { links: [{ id: "l1", status: "active", guardian_user_id: "p1", guardian_name: "Pat Parent" }] } });
    return Promise.resolve({ data: [] });
  });
}

test("a groom names the student and the guardian and opens the report", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  mockLoads({ is_lead: false, reports: [], mine: [] });
  api.post.mockResolvedValue({ data: {} });
  render(<ProtectedReportCard />);
  fireEvent.click(await screen.findByTestId("protected-report-open"));
  fireEvent.change(screen.getByTestId("protected-report-details"), { target: { value: "Pat shouted at Tina and grabbed her arm in the aisle." } });
  fireEvent.change(await screen.findByTestId("protected-report-student"), { target: { value: "s1" } });
  fireEvent.change(await screen.findByTestId("protected-report-guardian"), { target: { value: "p1" } });
  fireEvent.click(screen.getByTestId("protected-report-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("create", { details: "Pat shouted at Tina and grabbed her arm in the aisle.", about_user_id: "p1", about_description: undefined, student_profile_id: "s1", anonymous: false }));
  expect(screen.queryByTestId("protected-report-leads")).not.toBeInTheDocument();
});

test("a lead reads open reports and closes one with an outcome and a note", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [{ id: "r1", status: "open", details: "Concern text", created_at: "2026-09-23", reported_by_name: "Gus", about_role: "parent", guardian_notice_exception: true }] });
  api.post.mockResolvedValue({ data: {} });
  render(<ProtectedReportCard />);
  expect(await screen.findByTestId("protected-report-r1")).toHaveTextContent("guardian-notice exception in force");
  fireEvent.click(screen.getByTestId("protected-report-close-r1"));
  expect(screen.getByTestId("protected-report-confirm-r1")).toBeDisabled();
  fireEvent.change(screen.getByTestId("protected-report-outcome-r1"), { target: { value: "substantiated" } });
  fireEvent.change(screen.getByTestId("protected-report-note-r1"), { target: { value: "Contact restriction recorded" } });
  fireEvent.click(screen.getByTestId("protected-report-confirm-r1"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("close", { outcome: "substantiated", note: "Contact restriction recorded" }));
});

test("C48: a lead sees a closed report that still withholds the guardian and lets them back in after confirming", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [], withholding: [{ id: "r2", status: "closed", outcome: "referred_externally", closed_at: "2026-11-01", closed_by_name: "Max Manager", guardian_name: "Pat Parent", student_name: "Tina Teen", guardian_withheld: true }] });
  render(<ProtectedReportCard />);
  expect(await screen.findByTestId("protected-report-withheld-r2")).toHaveTextContent("closed referred externally");
  expect(screen.getByTestId("protected-report-withheld-r2")).toHaveTextContent("Pat Parent, guardian of Tina Teen");
  expect(screen.getByTestId("protected-report-withheld-r2")).toHaveTextContent("by Max Manager");
  expect(screen.getByTestId("protected-report-withheld-r2")).toHaveTextContent("Pat Parent gets no messages or notices about Tina Teen");
  fireEvent.click(screen.getByTestId("protected-report-restore-r2"));
  expect(mockAccessExecute).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("protected-report-restore-confirm-r2"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("restore", {}));
  expect(mockAccessForms.access_report_close.subjectId).toBe("r2");
});

test("C48: no withheld section when nothing is withheld", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [] });
  render(<ProtectedReportCard />);
  await screen.findByTestId("protected-report-leads");
  expect(screen.queryByTestId("protected-report-withholding")).not.toBeInTheDocument();
});

test("C48: when another report still withholds the guardian, the restore says so", async () => {
  const { toast } = require("sonner");
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [], withholding: [{ id: "r3", status: "closed", outcome: "substantiated", closed_at: "2026-11-01", guardian_name: "Pat Parent", student_name: "Tina Teen", guardian_withheld: true }] });
  mockAccessExecute.mockResolvedValue({ data: { ok: true, guardian_withheld: true } });
  render(<ProtectedReportCard />);
  fireEvent.click(await screen.findByTestId("protected-report-restore-r3"));
  fireEvent.click(screen.getByTestId("protected-report-restore-confirm-r3"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Another report still keeps this guardian off")));
});


test("C48: a lead's own report shows no close button", async () => {
  useAuth.mockReturnValue({ user: { id: "me", role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [{ id: "r9", status: "open", details: "My concern", created_at: "2026-11-01", reported_by_user_id: "me", reported_by_name: "Me", guardian_notice_exception: true }] });
  render(<ProtectedReportCard />);
  expect(await screen.findByTestId("protected-report-own-r9")).toHaveTextContent("another safeguarding lead closes it");
  expect(screen.queryByTestId("protected-report-close-r9")).not.toBeInTheDocument();
});


test("a lead sees when the open and closed cases withhold only rider profile link notices", async () => {
  useAuth.mockReturnValue({ user: { id: "lead", role: "barn_manager" } });
  const partial = { guardian_notice_exception: false, guardian_withheld: true, guardian_notice_scope: "rider_link" };
  mockLoads({ is_lead: true, mine: [], reports: [{ ...partial, id: "open-later", status: "open" }],
    withholding: [{ ...partial, id: "closed-later", outcome: "substantiated", guardian_name: "Pat", student_name: "Tina" }] });
  render(<ProtectedReportCard />);
  expect((await screen.findByTestId("protected-report-open-later")).textContent).toContain("rider profile link notices withheld");
  const closed = screen.getByTestId("protected-report-withheld-closed-later").textContent;
  expect(closed).toContain("Pat does not receive rider profile link notices about Tina");
  expect(closed).not.toContain("gets no messages");
});

test.each([
  ["rider_link", "none", "Rider profile link notices are restored for this guardian."],
  ["all", "rider_link", "Another report still withholds rider profile link notices."],
  ["rider_link", "all", "Another report still keeps this guardian off the student's messages and notices."],
  ["rider_link", null, "Restored on this report. Check the current safeguarding list for any remaining holds."],
])("a %s case restored with %s remaining uses the confirmed notice scope", async (scope, remaining, words) => {
  const { toast } = require("sonner");
  toast.success.mockClear();
  useAuth.mockReturnValue({ user: { id: "lead", role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [], withholding: [
    { id: "r-later", outcome: "substantiated", guardian_notice_scope: scope, guardian_name: "Pat", student_name: "Tina" }] });
  const result = remaining === null ? { ok: true } : { guardian_notice_scope: remaining, guardian_withheld: remaining !== "none" };
  mockAccessExecute.mockResolvedValue({ data: { state: "completed", result } });
  render(<ProtectedReportCard />);
  fireEvent.click(await screen.findByTestId("protected-report-restore-r-later"));
  fireEvent.click(screen.getByTestId("protected-report-restore-confirm-r-later"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(words));
});

test.each([
  [true, "Restored on this report. Another report still keeps this guardian off some notices. Check the current safeguarding list."],
  [false, "Restored on this report. Check the current safeguarding list for any remaining holds."],
])("a historical restore receipt with guardian_withheld=%s leaves the scope to the current list", async (still, words) => {
  const { toast } = require("sonner");
  toast.success.mockClear();
  useAuth.mockReturnValue({ user: { id: "lead", role: "barn_manager" } });
  mockLoads({ is_lead: true, mine: [], reports: [], withholding: [
    { id: "old", outcome: "substantiated", guardian_name: "Pat", student_name: "Tina", guardian_withheld: true }] });
  mockAccessExecute.mockResolvedValue({ data: { result: { guardian_withheld: still } } });
  render(<ProtectedReportCard />);
  fireEvent.click(await screen.findByTestId("protected-report-restore-old"));
  fireEvent.click(screen.getByTestId("protected-report-restore-confirm-old"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(words));
});

test.each(["direct", "recovered"])("a %s confirmed restore reports its scope once when refreshing removes the row", async mode => {
  const { toast } = require("sonner");
  toast.success.mockClear();
  useAuth.mockReturnValue({ user: { id: "lead", role: "barn_manager" } });
  const data = { is_lead: true, mine: [], reports: [], withholding: [
    { id: "disappears", outcome: "substantiated", guardian_notice_scope: "rider_link", guardian_name: "Pat", student_name: "Tina" }] };
  mockLoads(data);
  const result = { guardian_notice_scope: "none", guardian_withheld: false };
  mockUnmountAfterCompletion = true;  // useRegisteredEditor invalidates its return after its row unmounts
  mockAccessExecute.mockImplementation(async () => { data.withholding = []; return { data: result }; });
  render(<ProtectedReportCard />);
  const start = await screen.findByTestId("protected-report-restore-disappears");
  if (mode === "direct") {
    fireEvent.click(start);
    fireEvent.click(screen.getByTestId("protected-report-restore-confirm-disappears"));
  } else {
    data.withholding = [];
    await act(async () => { await mockAccessForms.access_report_close.onSuccess(result, "restore"); });
  }
  await waitFor(() => expect(screen.queryByTestId("protected-report-withheld-disappears")).toBeNull());
  expect(toast.success).toHaveBeenCalledWith("Rider profile link notices are restored for this guardian.");
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(mockAccessExecute).toHaveBeenCalledTimes(mode === "direct" ? 1 : 0);
});

test("the closed row can acknowledge the original close without announcing a restoration", async () => {
  const { toast } = require("sonner");
  toast.success.mockClear();
  useAuth.mockReturnValue({ user: { id: "lead", role: "barn_manager" } });
  const data = { is_lead: true, mine: [], reports: [], withholding: [
    { id: "previous-close", outcome: "substantiated", guardian_notice_scope: "rider_link", guardian_name: "Pat", student_name: "Tina" }] };
  mockLoads(data);
  render(<ProtectedReportCard />);
  await screen.findByTestId("protected-report-restore-previous-close");
  const reads = api.get.mock.calls.filter(([path]) => path === "/safeguarding/reports").length;
  await act(async () => {
    await mockAccessForms.access_report_close.onSuccess({ guardian_withheld: true, guardian_notice_scope: "rider_link" }, "close");
  });
  expect(toast.success).toHaveBeenCalledWith("Report closed");
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(mockAccessExecute).toHaveBeenCalledTimes(0);
  expect(api.get.mock.calls.filter(([path]) => path === "/safeguarding/reports").length).toBe(reads + 1);
  expect(screen.getByTestId("protected-report-withheld-previous-close")).toBeInTheDocument();
});
