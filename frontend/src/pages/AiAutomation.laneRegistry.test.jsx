import React from "react";
import { render, screen, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter } from "react-router-dom";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (x) => x }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: undefined }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: async () => true, update: async () => true, complete: async () => true, guardLeave: (action) => action(),
}) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

const lane = (id, extra = {}) => ({ id, label: `Lane ${id}`, task: "Task text.", effect: "private_draft_only",
  reviewer: "the drafter", state: "available", reason: null, manual_path: null, source_types: [], ...extra });
const draft = (extra) => lane("draft_extraction", { source_types: ["invoice", "voice_transcript"], ...extra });
const job = { id: "draft-1", source_type: "photo_inventory", status: "draft_ready", review_status: "pending_review",
  output_version: "a".repeat(64), draft_only: true, review_required: true,
  draft_result: { draft_inventory_candidates: [{ item_name: "Feed", quantity: 2, unit: "bags", category: "feed" }] } };
const serve = (lanes) => api.get.mockImplementation((url) => {
  if (url === "/ai/lanes") return lanes ? Promise.resolve({ data: { lanes } }) : Promise.reject({ response: { status: 404 } });
  if (url.includes("usage-policy")) return Promise.resolve({ data: {} });
  return Promise.resolve({ data: { jobs: [job] } });
});
const view = () => render(<MemoryRouter><AiAutomation /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

test("registry off keeps the existing static presentation", async () => {
  serve(null);
  view();
  expect(await screen.findByTestId("ai-draft-review-lane-invoices")).toBeInTheDocument();
  expect(screen.queryByTestId("ai-lane-registry")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("ai-draft-source-type")).getAllByRole("option").length).toBeGreaterThan(2);
  expect(await screen.findByTestId("ai-draft-official-save-open-inventory-draft-1")).toBeInTheDocument();
});

test("registry on shows only eligible lanes, their states, and offered source types", async () => {
  serve([draft(), lane("inventory_supply", { effect: "create_reviewed_inventory_records" }),
    lane("billing_invoice_preparation", { state: "not_activated", reason: "This optional lane is off here.", manual_path: "/billing" })]);
  view();
  expect(await screen.findByTestId("ai-lane-registry")).toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-review-lane-invoices")).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-lane-state-billing_invoice_preparation")).toHaveTextContent("Off here");
  expect(screen.getByTestId("ai-lane-reason-billing_invoice_preparation")).toHaveTextContent("This optional lane is off here.");
  expect(within(screen.getByTestId("ai-lane-reason-billing_invoice_preparation")).getByRole("link")).toHaveAttribute("href", "/billing");
  expect(screen.getByTestId("ai-lane-inventory_supply")).toHaveTextContent("new inventory records after your review");
  const options = within(screen.getByTestId("ai-draft-source-type")).getAllByRole("option").map((o) => o.value);
  expect(options).toEqual(["invoice", "voice_transcript"]);
  expect(screen.getByTestId("ai-draft-create")).not.toBeDisabled();
});

test("save actions the server does not offer are not shown", async () => {
  serve([draft()]);
  view();
  await screen.findByTestId("ai-lane-registry");
  expect(await screen.findByTestId("ai-draft-official-save-panel-draft-1")).toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-official-save-open-inventory-draft-1")).not.toBeInTheDocument();
});

test("an unavailable draft lane disables Create and says why", async () => {
  serve([draft({ state: "not_configured", reason: "AI extraction is not configured here. Enter details manually." })]);
  view();
  expect(await screen.findByTestId("ai-lane-reason-draft_extraction")).toHaveTextContent("not configured here");
  expect(screen.getByTestId("ai-draft-create")).toBeDisabled();
});
