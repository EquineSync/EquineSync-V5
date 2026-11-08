// Synthetic read-only page evidence for the expiry assertion in FF-10-AC007.
// The full clinical/source/recipient acceptance case is not exercised here.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

// Keep the real date formatters without creating a transport or auth request.
jest.mock("axios", () => ({
  create: () => ({ interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } } }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn(), request: jest.fn() },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// The unopened write form is outside this page-read slice.
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: () => null }));

import { api, fmtDate } from "../lib/api";
import { toast } from "sonner";
import HealthDocuments from "./HealthDocuments";

const NOW = Date.parse("2026-10-20T12:00:00Z");
const ENDPOINT = "/feature-modules/health-documents";
const record = (id, data = {}) => ({
  id, data: { horse_name: `Synthetic ${id}`, document_type: "coggins", ...data },
});
const response = (...records) => ({ data: { records } });
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const card = id => screen.getByTestId(`health-document-card-${id}`);
const refresh = () => fireEvent.click(screen.getByTestId("health-documents-refresh"));
const expectUnknown = element => {
  const view = within(element);
  const pill = view.getByText("Expiration unknown");
  expect(pill).toHaveClass("status-label");
  expect(pill).toHaveAttribute("data-tone", "neutral");
  expect(view.getByText("Expiration date unavailable")).toBeInTheDocument();
  expect(element).not.toHaveTextContent(/No expiration|NaN|\d+d left|expires today|expired/i);
};

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockReset();
  jest.spyOn(Date, "now").mockReturnValue(NOW);
});

afterEach(() => {
  for (const method of ["post", "put", "patch", "delete", "request"]) {
    expect(api[method]).not.toHaveBeenCalled();
  }
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.error).not.toHaveBeenCalled();
  for (const args of api.get.mock.calls) expect(args).toEqual([ENDPOINT]);
  jest.restoreAllMocks();
});

test.each([
  ["omitted", {}],
  ["null", { expires_at: null }],
  ["empty", { expires_at: "" }],
  ["whitespace", { expires_at: "   " }],
  ["unparseable", { expires_at: "synthetic-invalid-date" }],
  ["non-string", { expires_at: 42 }],
])("%s expiry stays unknown rather than asserting validity or non-expiration", async (_label, data) => {
  api.get.mockResolvedValueOnce(response(record("unknown", data)));
  render(<HealthDocuments />);
  await screen.findByTestId("health-document-card-unknown");
  expectUnknown(card("unknown"));
  expect(card("unknown")).not.toHaveTextContent("synthetic-invalid-date");
  expect(api.get).toHaveBeenCalledTimes(1);
});

test.each([
  ["2026-10-18T12:00:00Z", "expired", "critical"],
  ["2026-10-20T12:00:00Z", "expires today", "warning"],
  ["2026-10-30T12:00:00Z", "expires soon · 10d left", "warning"],
  ["2026-11-19T12:00:00Z", "expires soon · 30d left", "warning"],
  ["2026-11-20T12:00:00Z", "current · 31d left", "success"],
  ["2026-11-29T12:00:00Z", "current · 40d left", "success"],
])("usable expiry %s preserves its countdown, tone and date formatting", async (expiresAt, label, tone) => {
  api.get.mockResolvedValueOnce(response(record("dated", { expires_at: expiresAt })));
  render(<HealthDocuments />);
  await screen.findByTestId("health-document-card-dated");
  const view = within(card("dated"));
  expect(view.getByText(label)).toHaveAttribute("data-tone", tone);
  expect(view.getByText(`Expires ${fmtDate(expiresAt)}`)).toBeInTheDocument();
  expect(view.queryByText("Expiration unknown")).not.toBeInTheDocument();
});

test("date-only expiry keeps the existing UTC countdown and local calendar formatting", async () => {
  api.get.mockResolvedValueOnce(response(record("calendar", { expires_at: "2026-10-30" })));
  render(<HealthDocuments />);
  await screen.findByTestId("health-document-card-calendar");
  const view = within(card("calendar"));
  expect(view.getByText("expires soon · 10d left")).toHaveAttribute("data-tone", "warning");
  expect(view.getByText("Expires Oct 30, 2026")).toBeInTheDocument();
});

test("successful empty response remains the document-empty state, with no expiry claim", async () => {
  api.get.mockResolvedValueOnce(response());
  render(<HealthDocuments />);
  await screen.findByText("No documents tracked");
  expect(screen.queryByText("Expiration unknown")).not.toBeInTheDocument();
  expect(screen.queryByText("No expiration")).not.toBeInTheDocument();
});

test("initial rejection stays unavailable until a successful explicit refresh", async () => {
  api.get.mockRejectedValueOnce(new Error("synthetic unavailable")).mockResolvedValueOnce(response());
  render(<HealthDocuments />);
  await screen.findByText("Health documents unavailable");
  expect(screen.queryByText("No documents tracked")).not.toBeInTheDocument();
  expect(screen.queryByText("Expiration unknown")).not.toBeInTheDocument();
  expect(screen.queryByText("No expiration")).not.toBeInTheDocument();
  refresh();
  await screen.findByText("No documents tracked");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("failed refresh hides prior expiry and a later successful read shows the corrected source date", async () => {
  const failedRead = deferred();
  const recoveredRead = deferred();
  api.get.mockResolvedValueOnce(response(record("corrected")))
    .mockReturnValueOnce(failedRead.promise).mockReturnValueOnce(recoveredRead.promise);
  render(<HealthDocuments />);
  await screen.findByTestId("health-document-card-corrected");
  expectUnknown(card("corrected"));
  refresh();
  expect(screen.getByText("Loading documents…")).toBeInTheDocument();
  expect(screen.queryByTestId("health-document-card-corrected")).not.toBeInTheDocument();
  await act(async () => { failedRead.reject(new Error("synthetic refresh failure")); });
  expect(screen.getByText("Health documents unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Expiration unknown")).not.toBeInTheDocument();
  expect(screen.queryByText("No documents tracked")).not.toBeInTheDocument();
  refresh();
  await act(async () => { recoveredRead.resolve(response(record("corrected", { expires_at: "2026-10-30T12:00:00Z" }))); });
  expect(within(card("corrected")).getByText("expires soon · 10d left")).toHaveAttribute("data-tone", "warning");
  expect(within(card("corrected")).getByText(`Expires ${fmtDate("2026-10-30T12:00:00Z")}`)).toBeInTheDocument();
  expect(screen.queryByText("Expiration unknown")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(3);
});

test("mixed documents retain their own expiry through type and text filters without writes", async () => {
  api.get.mockResolvedValueOnce(response(
    record("unknown", { document_type: "coggins", shared_with: "Synthetic reviewer" }),
    record("dated", { document_type: "vaccine", expires_at: "2026-11-29T12:00:00Z" }),
  ));
  render(<HealthDocuments />);
  await screen.findByTestId("health-document-card-unknown");
  expectUnknown(card("unknown"));
  expect(within(card("dated")).getByText("current · 40d left")).toHaveAttribute("data-tone", "success");
  fireEvent.click(screen.getByTestId("health-documents-filter-vaccine"));
  expect(screen.queryByTestId("health-document-card-unknown")).not.toBeInTheDocument();
  expect(card("dated")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("health-documents-filter-all"));
  fireEvent.change(screen.getByTestId("health-documents-search"), { target: { value: "Synthetic unknown" } });
  expectUnknown(card("unknown"));
  expect(screen.queryByTestId("health-document-card-dated")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("health-documents-search"), { target: { value: "" } });
  expect(within(card("dated")).getByText("current · 40d left")).toHaveAttribute("data-tone", "success");
  expect(api.get).toHaveBeenCalledTimes(1);
});
