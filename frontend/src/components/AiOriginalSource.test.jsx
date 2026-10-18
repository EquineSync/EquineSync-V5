import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import AiOriginalSource from "./AiOriginalSource";
import AiAutomation from "../pages/AiAutomation";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => "barn-a" }, fmtDate: () => "Today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));
jest.mock("./AiWorkflowPanel", () => () => null);
jest.mock("./AiProviderPersistence", () => ({ __esModule: true, default: () => null, AiPersistenceDisclosure: () => null }));
jest.mock("./OfficialRecordsSection", () => () => null);
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const hash = "a".repeat(64);
const source = { id: "source-1", mime_type: "text/plain", status: "inline_ready", sha256: hash, byte_size: 32 };
const props = { jobId: "job-1", source, sourceType: "training_note", contextKey: "adult:barn-a", authorized: true };
const text = '<script>window.privateSource=true</script> Keep original instructions unchanged.';
const response = (overrides = {}) => ({ data: { source: { ...source, source_type: props.sourceType, read_only: true, original: true, text, ...overrides } } });
const deferred = () => { let resolve; let reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "actor-a", barn_id: "barn-a", role: "barn_manager" } });
  useProtectedDraft.mockReturnValue({ snapshot: { status: "ready" }, isReady: true, canSubmit: true });
  api.get.mockResolvedValue(response());
});
const clickOpen = () => fireEvent.click(screen.getByRole("button", { name: "View original source" }));

test("explicit read fetches exact original source and renders escaped text without storage or mutations", async () => {
  const storage = jest.spyOn(Storage.prototype, "setItem");
  const { container } = render(<AiOriginalSource {...props} />);
  expect(api.get).not.toHaveBeenCalled(); clickOpen();
  expect(await screen.findByLabelText("Original input text")).toHaveTextContent(text);
  expect(container.querySelector("script")).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/ai/draft-jobs/job-1/original-source");
  expect(api.post).not.toHaveBeenCalled(); expect(api.put).not.toHaveBeenCalled(); expect(api.delete).not.toHaveBeenCalled();
  expect(storage).not.toHaveBeenCalled(); storage.mockRestore();
});
test("rapid duplicate clicks issue one read; close ignores its late result", async () => {
  const pending = deferred(); api.get.mockReturnValue(pending.promise);
  render(<AiOriginalSource {...props} />); clickOpen(); clickOpen();
  expect(api.get).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Close original source" }));
  await act(async () => pending.resolve(response()));
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument();
});
test("close clears already displayed text and a later open requires another explicit read", async () => {
  render(<AiOriginalSource {...props} />); clickOpen(); await screen.findByLabelText("Original input text");
  fireEvent.click(screen.getByRole("button", { name: "Close original source" }));
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument(); expect(api.get).toHaveBeenCalledTimes(1);
  clickOpen(); await screen.findByLabelText("Original input text"); expect(api.get).toHaveBeenCalledTimes(2);
});
test.each(["actor-b:barn-a", "adult:barn-b"])("context %s clears displayed text and ignores prior late response", async (contextKey) => {
  const { rerender } = render(<AiOriginalSource {...props} />); clickOpen(); await screen.findByLabelText("Original input text");
  const pending = deferred(); api.get.mockReturnValue(pending.promise); clickOpen();
  rerender(<AiOriginalSource {...props} contextKey={contextKey} />);
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument();
  await act(async () => pending.resolve(response())); expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument();
});
test("unmount invalidates an in-flight read and remount does not restore plaintext", async () => {
  const pending = deferred(); api.get.mockReturnValue(pending.promise);
  const { unmount } = render(<AiOriginalSource {...props} />); clickOpen(); unmount();
  await act(async () => pending.resolve(response())); render(<AiOriginalSource {...props} />);
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument(); expect(api.get).toHaveBeenCalledTimes(1);
});
test("recovery lock clears original text and refuses reads", async () => {
  const { rerender } = render(<AiOriginalSource {...props} />); clickOpen(); await screen.findByLabelText("Original input text");
  rerender(<AiOriginalSource {...props} locked />);
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "View original source" })).toBeDisabled(); clickOpen(); expect(api.get).toHaveBeenCalledTimes(1);
});
test.each([401, 403, 404])("access %s clears text and stays disabled within current context", async (status) => {
  render(<AiOriginalSource {...props} />); clickOpen(); await screen.findByLabelText("Original input text");
  api.get.mockRejectedValue({ response: { status, data: { detail: "private server detail" } } }); clickOpen();
  await screen.findByText(/Original source access is unavailable/);
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument(); expect(screen.queryByText("private server detail")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "View original source" })).toBeDisabled();
});
test("legacy unavailable result is truthful and does not claim retained original text", async () => {
  api.get.mockRejectedValue({ response: { status: 409, data: { detail: { code: "ai_original_source_unavailable" } } } });
  render(<AiOriginalSource {...props} />); clickOpen(); await screen.findByText("The original text is not available for this draft.");
  expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument(); expect(api.get).toHaveBeenCalledTimes(1);
});
test.each([{ id: "another-source" }, { read_only: false }, { original: false }, { sha256: "b".repeat(64) }, { source_type: "invoice" }])("mismatched or unverified source remains hidden: %j", async (override) => {
  api.get.mockResolvedValue(response(override)); render(<AiOriginalSource {...props} />); clickOpen();
  await screen.findByText(/could not be verified/); expect(screen.queryByLabelText("Original input text")).not.toBeInTheDocument();
});
test.each([{ authorized: false }, { sourceType: "billing_context" }, { source: { ...source, mime_type: "application/pdf", status: "confirmed" } }])("unavailable context makes no request: %j", (override) => {
  render(<AiOriginalSource {...props} {...override} />); expect(screen.queryByRole("button")).not.toBeInTheDocument(); expect(api.get).not.toHaveBeenCalled();
});
test("page keeps source readable for saved jobs and per-job recovery lock clears it", async () => {
  const job = { id: props.jobId, source_type: props.sourceType, source, output_version: 1, status: "completed", review_status: "official_saved", draft_result: {}, save_receipt: { saved_records: [] } };
  api.get.mockImplementation(async (path) => {
    if (path === "/ai/draft-jobs?limit=25") return { data: { jobs: [job] } };
    if (path === "/ai/draft-jobs/usage-policy") return { data: {} };
    if (path === "/recovery-drafts") return { data: { drafts: [] } };
    if (path.endsWith("/original-source")) return response();
    throw new Error("unexpected API read");
  });
  render(<AiAutomation />); await screen.findByRole("button", { name: "View original source" }); clickOpen();
  await screen.findByLabelText("Original input text");
  const recovery = useProtectedDraft.mock.calls.map(([options]) => options).find((options) => options.adapter === "ai_review");
  act(() => recovery.onLock());
  const card = screen.getByTestId("ai-draft-job-job-1");
  expect(within(card).queryByLabelText("Original input text")).not.toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "View original source" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
