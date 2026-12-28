import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import CareHandoffPanel from "./CareHandoffPanel";
import { api } from "../lib/api";

let mockUser;
let mockDrafts;
const mockPreserve = jest.fn();
const mockComplete = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {
  mockDrafts[options.recordId] = options;
  return { ready: true, status: "ready", preserve: mockPreserve, complete: mockComplete, guardLeave: action => action() };
} }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <span>Private recovery ready</span> }));

const job = { id: "job", source_type: "voice_transcript", output_version: "a".repeat(64) };
const feed = { candidate_id: "f".repeat(32), kind: "feed_completed", horse_name: "Valencia", source_quote: "Fed Valencia" };
const observation = { candidate_id: "b".repeat(32), kind: "observation", horse_name: "Clover", source_quote: "noticed missing blanket for Clover" };
const med = { candidate_id: "c".repeat(32), kind: "unsupported", horse_name: "Valencia", source_quote: "Gave medication to Valencia" };
const view = item => ({ candidate: item, horse: { id: item === observation ? "clover" : "valencia", name: item.horse_name },
  planned: { feeding: { amount_value: 2, amount_unit: "flakes" } }, source_version: "v".repeat(64), output_version: job.output_version, already_recorded: null });
const mount = () => render(<MemoryRouter><CareHandoffPanel job={job} /></MemoryRouter>);
beforeEach(() => {
  jest.clearAllMocks(); mockDrafts = {}; mockUser = { id: "reviewer", barn_id: "barn", role: "barn_manager" };
  mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true);
  api.get.mockImplementation(async path => {
    if (path === "/recovery-drafts") return { data: { drafts: [], has_more: false } };
    if (path === "/ai/care-handoffs/job") return { data: { candidates: [feed, observation, med], output_version: job.output_version } };
    if (path === "/horses") return { data: [{ id: "valencia", name: "Valencia" }, { id: "clover", name: "Clover" }] };
    if (path.includes(feed.candidate_id)) return { data: view(feed) };
    if (path.includes(observation.candidate_id)) return { data: view(observation) };
    throw new Error("Unplanned GET " + path);
  });
  api.post.mockImplementation(async (path, body) => ({ data: { state: "completed", request_id: body.request_id, adapter: "ai_care_handoff", action: "record", result: { ok: true, id: "owning-care-row" } } }));
});
async function openFeed() {
  await userEvent.click(screen.getByRole("button", { name: "Review Care Items" }));
  await userEvent.selectOptions(await screen.findByLabelText("Horse for Fed Valencia"), "valencia");
  await userEvent.click(screen.getByRole("button", { name: "Review Current Care Information" }));
  return screen.findByRole("checkbox", { name: /I reviewed this exact passage/ });
}

test("two candidates remain separate and only individually confirmed feed is posted", async () => {
  mount(); const checkbox = await openFeed();
  expect(screen.getByRole("button", { name: "Record This Feeding" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Horse for noticed missing blanket for Clover")).toHaveValue("");
  expect(screen.getByText("This item cannot be recorded through the care handoff.")).toBeInTheDocument();
  await userEvent.click(checkbox); await userEvent.click(screen.getByRole("button", { name: "Record This Feeding" }));
  await screen.findByText(/Care report recorded now/);
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path, body, config] = api.post.mock.calls[0];
  expect(path).toBe("/editor-commands/ai_care_handoff/record");
  expect(body.context).toEqual({ subject_id: "valencia", record_id: `job~${feed.candidate_id}`, source_version: "ai-care-handoff:v1" });
  expect(body.data).toEqual({ expected_output_version: job.output_version, confirm_exact_item: true });
  expect(config).toEqual({ _expectedUser: "reviewer", _expectedBarn: "barn" });
  expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
  expect(screen.getByRole("link", { name: "Open the horse’s Care Ledger" })).toHaveAttribute("href", "/horses/valencia?tab=care");
});

test("quota failure prevents command dispatch", async () => {
  mockPreserve.mockRejectedValue(new Error("Private journal full")); mount(); await userEvent.click(await openFeed());
  await userEvent.click(screen.getByRole("button", { name: "Record This Feeding" }));
  await screen.findByRole("alert"); expect(api.post).not.toHaveBeenCalled();
});

test("restoration clears approval and forces current source review", async () => {
  mount(); await userEvent.click(await openFeed());
  const options = mockDrafts[`job~${feed.candidate_id}`];
  act(() => options.onRestore({ form: { reviewedOutputVersion: job.output_version }, baseVersion: "older", pendingCreate: null }));
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Review Current Care Information" }));
  expect(await screen.findByRole("checkbox")).not.toBeChecked(); expect(api.post).not.toHaveBeenCalled();
});

test("unknown result offers only original receipt check and never another POST", async () => {
  api.post.mockRejectedValue(new Error("Response lost")); mount(); await userEvent.click(await openFeed());
  await userEvent.click(screen.getByRole("button", { name: "Record This Feeding" }));
  const check = await screen.findByRole("button", { name: "Check Saved Care Action" });
  const requestId = api.post.mock.calls[0][1].request_id;
  api.get.mockResolvedValue({ data: { state: "pending", request_id: requestId, adapter: "ai_care_handoff", action: "record" } });
  await userEvent.click(check);
  expect(api.get).toHaveBeenLastCalledWith(`/editor-commands/ai_care_handoff/record/${requestId}`, expect.any(Object));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("authorized recovery discovery opens prior horse context without submitting", async () => {
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async (path, config) => path === "/recovery-drafts" ? { data: { drafts: [{ subject_id: "valencia", record_id: `job~${feed.candidate_id}` }], has_more: false } } : get(path, config));
  mount(); await screen.findByRole("button", { name: "Review Current Care Information" });
  expect(mockDrafts[`job~${feed.candidate_id}`].subjectId).toBe("valencia"); expect(api.post).not.toHaveBeenCalled();
});

test("already recorded candidate cannot be confirmed again", async () => {
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async (path, config) => path.includes(feed.candidate_id) ? { data: { ...view(feed), already_recorded: { id: "saved", horse_id: "valencia" } } } : get(path, config));
  mount(); await userEvent.click(screen.getByRole("button", { name: "Review Care Items" }));
  await userEvent.selectOptions(await screen.findByLabelText("Horse for Fed Valencia"), "valencia");
  await userEvent.click(screen.getByRole("button", { name: "Review Current Care Information" }));
  await screen.findByText(/already has a saved care record/);
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test("old account read cannot restore candidate content", async () => {
  let resolve; const get = api.get.getMockImplementation();
  api.get.mockImplementation((path, config) => path === "/ai/care-handoffs/job" ? new Promise(done => { resolve = done; }) : get(path, config));
  const mounted = mount(); await userEvent.click(screen.getByRole("button", { name: "Review Care Items" }));
  mockUser = { ...mockUser, id: "replacement" }; mounted.rerender(<MemoryRouter><CareHandoffPanel job={job} /></MemoryRouter>);
  await act(async () => resolve({ data: { candidates: [feed] } }));
  expect(screen.queryByText("Fed Valencia")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test.each(["horse_owner", "rider", "parent", "working_student"])("%s has no owning care handoff", role => {
  mockUser.role = role; mount(); expect(screen.queryByRole("button")).not.toBeInTheDocument(); expect(api.get).not.toHaveBeenCalled();
});

test("a care action that never arrived can be withdrawn once the check finds no receipt", async () => {
  api.post.mockRejectedValueOnce(new Error("Response lost")); mount(); await userEvent.click(await openFeed());
  await userEvent.click(screen.getByRole("button", { name: "Record This Feeding" }));
  const check = await screen.findByRole("button", { name: "Check Saved Care Action" });
  expect(screen.queryByRole("button", { name: "Withdraw This Action" })).not.toBeInTheDocument();
  const requestId = api.post.mock.calls[0][1].request_id;
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: { code: "editor_receipt_unknown", message: "Keep this input held.", can_withdraw: true } } } });
  await userEvent.click(check);
  const words = "This action was not sent. Your input is still here.";
  api.post.mockResolvedValue({ data: { state: "withdrawn", rejection_code: "withdrawn_before_claim", request_id: requestId, adapter: "ai_care_handoff", action: "record", message: words } });
  await userEvent.click(await screen.findByRole("button", { name: "Withdraw This Action" }));
  expect(await screen.findByText(words)).toBeInTheDocument();
  expect(api.post).toHaveBeenLastCalledWith("/editor-commands/ai_care_handoff/record/withdraw", { request_id: requestId, barn_id: "barn",
    context: { subject_id: "valencia", record_id: `job~${feed.candidate_id}`, source_version: "ai-care-handoff:v1" } }, expect.any(Object));
  expect(screen.queryByRole("button", { name: "Check Saved Care Action" })).not.toBeInTheDocument();
});
