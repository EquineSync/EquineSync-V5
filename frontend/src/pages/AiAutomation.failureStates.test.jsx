import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import AiAutomation from "./AiAutomation";
import { extractionFailureMessage } from "../components/AiExtractionFailure";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (x) => x }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: undefined }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: async () => true, update: async () => true, complete: async () => true, guardLeave: (action) => action(),
}) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

const today = new Date().toISOString().slice(0, 10);
const usage = (extra) => ({ date: today, enforcement_enabled: true, draft_jobs_created: 50, daily_job_limit: 50, remaining_jobs: 0,
  estimated_tokens_used: 0, daily_estimated_token_limit: 200000, remaining_estimated_tokens: 200000,
  source_bytes_processed: 0, daily_source_byte_limit: 1000, remaining_source_bytes: 1000, ...extra });
const serve = (policy) => api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("usage-policy") ? { usage: policy } : { jobs: [] } }));

beforeEach(() => { jest.clearAllMocks(); });

test("an enforced, fully used job allowance disables Create and names the manual path", async () => {
  serve(usage());
  render(<AiAutomation />);
  expect(await screen.findByTestId("ai-draft-budget-spent")).toHaveTextContent("enter verified details manually");
  expect(screen.getByTestId("ai-draft-create")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("monitor-only or remaining allowance keeps Create available", async () => {
  serve(usage({ enforcement_enabled: false }));
  const { unmount } = render(<AiAutomation />);
  await screen.findByTestId("ai-draft-budget-guardrail");
  expect(screen.getByTestId("ai-draft-create")).not.toBeDisabled();
  expect(screen.queryByTestId("ai-draft-budget-spent")).not.toBeInTheDocument();
  unmount();
  serve(usage({ remaining_jobs: 3, draft_jobs_created: 47 }));
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-budget-guardrail");
  expect(screen.getByTestId("ai-draft-create")).not.toBeDisabled();
});

test("a structured budget refusal shows its exact message", async () => {
  const { toast } = require("sonner");
  serve(usage({ remaining_jobs: 1, draft_jobs_created: 49 }));
  api.post.mockRejectedValue({ response: { status: 429, data: { detail: {
    code: "ai_budget_exhausted", limit: "daily_estimated_token_limit", provider_called: false,
    message: "Daily AI estimated token budget reached. Nothing was sent to the AI provider. Enter the details manually, or try again after the daily reset." } } } });
  render(<AiAutomation />);
  await userEvent.type(await screen.findByTestId("ai-draft-source-text"), "Hay 10 bales");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Nothing was sent to the AI provider")));
});

test("new failure categories have exact copy; unknown outcomes still win", () => {
  const failed = (failure_category) => extractionFailureMessage({ status: "extraction_failed", failure_category });
  expect(failed("provider_rate_limited")).toMatch(/busy and did not take this request/);
  expect(failed("provider_unavailable")).toMatch(/not available to this service/);
  expect(failed("source_mismatch")).toMatch(/was not sent to the AI provider/);
  expect(failed("not_a_category")).toBe("The recorded extraction failed.");
  expect(extractionFailureMessage({ status: "extraction_outcome_unknown", failure_category: "provider_rate_limited" }))
    .toMatch(/outcome is unknown/);
});

test("a policy read before the daily reset does not keep Create disabled", async () => {
  serve(usage({ date: "2000-01-01" }));
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-budget-guardrail");
  expect(screen.getByTestId("ai-draft-create")).not.toBeDisabled();
});

test("a not-configured refusal is definite: no held request, Create stays a new request", async () => {
  const { toast } = require("sonner");
  serve(usage({ remaining_jobs: 5, draft_jobs_created: 45 }));
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: { code: "ai_provider_not_configured", provider_called: false,
    manual_entry_available: true, message: "AI extraction is not configured here. Nothing was sent to a provider. Enter the details manually." } } } });
  render(<AiAutomation />);
  await userEvent.type(await screen.findByTestId("ai-draft-source-text"), "Hay 10 bales");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("not configured here")));
  expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Create draft extraction");
});
