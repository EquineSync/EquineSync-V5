import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import ReportFamilyDownloads from "./ReportFamilyDownloads";
import Reports from "../pages/Reports";
import { getRoleNavigation } from "../lib/roleNavigation";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
const families = { items: [{ key: "finance", label: "Finance", readable: true }, { key: "horse", label: "Horse", readable: true }] };
let click;
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "manager", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  api.get.mockResolvedValue({ data: families });
  api.post.mockResolvedValue({ data: new Blob(["SYNTHETIC"]), headers: { "content-type": "application/pdf" } });
  URL.createObjectURL = jest.fn(() => "blob:synthetic"); URL.revokeObjectURL = jest.fn();
  click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});
afterEach(() => click.mockRestore());
test.each(["barn_owner", "barn_manager", "admin"])("%s ordinary Reports entry reaches downloads while onboarding remains", async (role) => {
  mockUser.role = role;
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/reports/families" ? families : url.includes("nudge") ? [] : null }));
  const entry = getRoleNavigation(mockUser).flatMap((section) => section.items).find((item) => item.to === "/reports");
  expect(entry.label).toBe("Reports & Downloads");
  render(<MemoryRouter initialEntries={["/home"]}><Routes><Route path="/home" element={<Link to={entry.to}>{entry.label}</Link>} /><Route path="/reports" element={<Reports />} /></Routes></MemoryRouter>);
  await userEvent.click(screen.getByRole("link", { name: "Reports & Downloads" }));
  expect(await screen.findByRole("button", { name: "Download Finance PDF" })).toBeEnabled();
  expect(screen.getByRole("heading", { name: "Reports & Downloads" })).toBeInTheDocument();
  expect(screen.queryByText("Custom builder")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Download Finance PDF" }));
  expect(api.post).toHaveBeenCalledWith("/reports/families/finance/export", { format: "pdf" }, { _expectedUser: "manager", _expectedBarn: "barn-a", responseType: "blob" });
  expect(click).toHaveBeenCalledTimes(1); expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:synthetic");
});
test.each(["xlsx", "manifest"])("explicit %s export uses current source and no automatic export", async (format) => {
  api.post.mockResolvedValue({ data: { sections: [], skipped_sources: ["payments"] }, headers: {} });
  render(<ReportFamilyDownloads />);
  const button = await screen.findByRole("button", { name: `Download Finance ${format === "xlsx" ? "Excel" : "Manifest"}` });
  expect(api.post).not.toHaveBeenCalled(); await userEvent.click(button);
  expect(api.post.mock.calls[0][1]).toEqual({ format }); expect(click).toHaveBeenCalledTimes(1);
  if (format === "manifest") expect(screen.getByRole("status")).toHaveTextContent("Sources you cannot access were omitted");
});
test.each(["minor_13_to_17", "under_13", "unknown"])("%s management account cannot export Finance but retains permitted horse report", async (minor_status) => {
  mockUser.minor_status = minor_status; render(<ReportFamilyDownloads />);
  expect(await screen.findByRole("button", { name: "Download Finance PDF" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Download Finance PDF" })); expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Download Horse PDF" })); expect(api.post.mock.calls[0][0]).toBe("/reports/families/horse/export");
});
test("source denial and failed load have no download; refresh can load current scope", async () => {
  api.get.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: { items: [{ key: "finance", label: "Finance", readable: false }] } });
  render(<ReportFamilyDownloads />); expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByRole("button", { name: "Download Finance PDF" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Refresh Report Downloads" }));
  expect(await screen.findByRole("button", { name: "Download Finance PDF" })).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
});
test.each(["actor", "facility", "age"])("late download is not delivered after changed %s", async (change) => {
  let resolve; api.post.mockImplementation(() => new Promise((r) => { resolve = r; }));
  const { rerender } = render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Download Finance PDF" }));
  mockUser = { ...mockUser, ...(change === "actor" ? { id: "other" } : change === "facility" ? { barn_id: "barn-b" } : { minor_status: "minor_13_to_17" }) };
  rerender(<ReportFamilyDownloads />);
  await act(async () => resolve({ data: new Blob(["OLD FINANCE"]), headers: {} }));
  expect(click).not.toHaveBeenCalled(); expect(URL.createObjectURL).not.toHaveBeenCalled(); expect(screen.queryByText(/download prepared/)).not.toBeInTheDocument();
});
test("late catalogue cannot replace another context and forced seal cancels download", async () => {
  const replies = []; api.get.mockImplementation(() => new Promise((r) => replies.push(r)));
  const { rerender } = render(<ReportFamilyDownloads />); mockUser = { ...mockUser, barn_id: "barn-b" }; rerender(<ReportFamilyDownloads />);
  await act(async () => replies[1]({ data: { items: [{ key: "horse", label: "Current horse", readable: true }] } }));
  await act(async () => replies[0]({ data: families })); expect(screen.queryByRole("button", { name: "Download Finance PDF" })).not.toBeInTheDocument();
  let resolve; api.post.mockImplementation(() => new Promise((r) => { resolve = r; }));
  await userEvent.click(screen.getByRole("button", { name: "Download Current horse PDF" }));
  await act(async () => sealRecovery()); await act(async () => resolve({ data: new Blob(["OLD"]), headers: {} }));
  expect(click).not.toHaveBeenCalled(); expect(screen.getByRole("status")).toHaveTextContent("locked");
});
test("failed export is explicit and never creates a download or automatically retries", async () => {
  api.post.mockRejectedValue(new Error("access revoked")); render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Download Finance PDF" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be downloaded"); expect(click).not.toHaveBeenCalled(); expect(api.post).toHaveBeenCalledTimes(1);
});
test.each(["horse_owner", "parent", "trainer", "rider"])("%s does not acquire the existing management Reports route", (role) => {
  mockUser.role = role; render(<ReportFamilyDownloads />);
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled(); expect(screen.queryByRole("heading", { name: "Report Downloads" })).not.toBeInTheDocument();
});

test.each(["pdf", "manifest"])("partial %s report is disclosed and submitted filters are exact", async (format) => {
  api.post.mockResolvedValue({ data: format === "manifest" ? { context: { coverage_state: "partial_due_to_source_cap" } } : new Blob(["SYNTHETIC"]), headers: { "x-equinesync-coverage": "partial_due_to_source_cap" } });
  render(<ReportFamilyDownloads />);
  await screen.findByRole("button", { name: "Download Horse PDF" });
  await userEvent.type(screen.getByLabelText("Status"), "paid");
  await userEvent.type(screen.getByLabelText("Category"), "hay");
  await userEvent.click(screen.getByRole("button", { name: `Download Horse ${format === "manifest" ? "Manifest" : "PDF"}` }));
  expect(api.post.mock.calls[0][1]).toEqual({ format, filters: { status: "paid", category: "hay" } });
  expect(screen.getByRole("status")).toHaveTextContent("partial report");
  expect(screen.getByRole("status")).toHaveTextContent("2,000");
  expect(api.post).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: "Clear Report Filters" }));
  expect(screen.getByLabelText("Status")).toHaveValue(""); expect(screen.getByLabelText("Category")).toHaveValue("");
});
