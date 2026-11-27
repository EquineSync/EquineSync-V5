import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import CareChecklistPanel from "./CareChecklistPanel";
import { api } from "../lib/api";
let mockUser, mockRecovery, mockRestore;
const mockPreserve = jest.fn(async () => true);
const mockComplete = jest.fn(async () => true);
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  mockRecovery[options.adapter] = options;
  require("react").useEffect(() => { if (mockRestore?.adapter === options.adapter && options.enabled !== false) options.onRestore(mockRestore.value); }, [options.enabled]);
  return { ready: true, preserve: mockPreserve, complete: mockComplete };
} }));
const source = { id: "profile:feeding", label: "Recorded feeding", values: { amount_value: 1, schedule: "morning" }, as_of: null };
const legacy = { id: "legacy:feeding", label: "Legacy feeding", values: { text: "2 scoops in morning" }, as_of: null };
const context = { horse_id: "horse", horse_name: "Cedar", source_version: "a".repeat(64), configured: true, sources: [source, legacy] };
const view = { request_id: "req", job: { id: "job", status: "draft_ready", output_version: "b".repeat(64) },
  original: { horse_context: { id: "horse" }, source_version: context.source_version, sources: [source, legacy], photo: { observations: [{ text: "C? 2 scoops" }] } }, source_current: true, effect: "private_review_only",
  proposal: { items: [{ sources: [source, legacy], questions: ["Which instruction is current?"] }], source_references_valid: true, conflicts: ["Amounts disagree"] },
  required_clarifications: [{ id: "instruction_conflict", message: "Resolve the conflicting instructions." }, { id: "horse_identity", message: "Verify the horse in the photo." }] };
const copy = x => JSON.parse(JSON.stringify(x));
beforeEach(() => {
  jest.clearAllMocks(); mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" }; mockRecovery = {}; mockRestore = null;
  api.get.mockImplementation(async path => {
    if (path.endsWith("/context")) return { data: copy(context) };
    if (path.endsWith("/photos")) return { data: { photos: [{ id: "photo", output_version: "c".repeat(64), created_at: null }] } };
    if (path.endsWith("/jobs")) return { data: { jobs: [{ id: "job", created_at: null }] } };
    if (path.endsWith("/jobs/job")) return { data: copy(view) };
    if (path.includes("/create-receipts/")) return { data: { ...copy(view), request_id: path.split("/").pop() } };
    throw new Error("Unplanned path " + path);
  });
  api.post.mockImplementation(async (path, body) => path.endsWith("/prepare") ? { data: { job: view.job, request_id: body.request_id } } : { data: { receipt: { state: "completed", job_id: "job", request_id: body.request_id, output_version: body.expected_output_version, effect: "private_review_only", message: "Private checklist reviewed. No care plan or care action was changed." } } });
});
async function openSources() {
  await userEvent.click(screen.getByRole("button", { name: "Open private checklist preparation" }));
  await userEvent.click(screen.getByRole("button", { name: "Load current care sources" }));
  await screen.findByText("Cedar: separate recorded instructions");
}
async function openReview() {
  await openSources(); await userEvent.click(screen.getByRole("button", { name: /Open checklist 1/ }));
  await userEvent.click(screen.getByRole("button", { name: "Reload this private proposal" }));
  await screen.findByText("Photo observations — uncertain, not horse identification");
}

test.each(["rider", "groom", "trainer", "horse_owner"])("%s never mounts protected recovery or API", role => {
  mockUser.role = role; render(<CareChecklistPanel horseId="horse" />); expect(api.get).not.toHaveBeenCalled(); expect(mockRecovery).toEqual({});
});
test("explicit reads keep distinct sources and do not generate", async () => {
  render(<CareChecklistPanel horseId="horse" />); expect(api.get).not.toHaveBeenCalled(); await openSources();
  expect(screen.getByText(/2 scoops in morning/)).toBeInTheDocument(); expect(screen.getByText(/amount_value/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled(); expect(screen.getByRole("link", { name: "AI Review" })).toHaveAttribute("href", "/ai-automation");
  expect(screen.getByRole("button", { name: "Generate private checklist proposal" })).toBeDisabled();
});
test("single generation preserves original request before POST and reopens receipt", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openSources();
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Recorded feeding/ }));
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Legacy feeding/ }));
  await userEvent.selectOptions(screen.getByLabelText("Photo extraction"), "photo");
  await userEvent.click(screen.getByRole("button", { name: "Generate private checklist proposal" }));
  await screen.findByText("Private proposal ready. Review its sources and required clarifications.");
  expect(api.post).toHaveBeenCalledTimes(1);
  const body = api.post.mock.calls[0][1]; expect(body.source_ids).toEqual([source.id, legacy.id]); expect(body.photo_output_version).toBe("c".repeat(64));
  expect(mockPreserve.mock.calls[0][0].pendingCreate.body).toEqual(body);
  expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
  expect(mockRecovery.ai_care_intake.value.pendingCreate).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Start another checklist" }));
  expect(mockComplete).toHaveBeenCalledTimes(1); expect(mockRecovery.ai_care_intake.value.sourceIds).toEqual([]);
});
test("unknown generation retains exact body and performs GET-only reconciliation", async () => {
  api.post.mockRejectedValueOnce(new Error("unknown")); render(<CareChecklistPanel horseId="horse" />); await openSources();
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Recorded feeding/ }));
  await userEvent.click(screen.getByRole("button", { name: "Generate private checklist proposal" }));
  const check = await screen.findByRole("button", { name: "Check original generation receipt" });
  const body = api.post.mock.calls[0][1]; await userEvent.click(check);
  await screen.findByText("Private proposal ready. Review its sources and required clarifications.");
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get.mock.calls.some(([path]) => path.endsWith(body.request_id))).toBe(true);
});
test("conflict and ambiguous photo block until fresh explicit private confirmation", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  const confirm = screen.getByRole("button", { name: "Confirm private review — no care changes" }); expect(confirm).toBeDisabled();
  await userEvent.type(screen.getByLabelText("instruction_conflict"), "Verified the instruction owner clarification.");
  expect(confirm).toBeDisabled(); await userEvent.type(screen.getByLabelText("horse_identity"), "Verified the actual horse with its custodian.");
  expect(confirm).toBeDisabled(); await userEvent.click(screen.getByRole("checkbox", { name: /I verified the source questions/ }));
  await userEvent.click(confirm); await screen.findByText("Private checklist reviewed. No care plan or care action was changed.");
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.post.mock.calls[0][0]).toMatch(/\/jobs\/job\/review$/);
  expect(api.post.mock.calls[0][1].clarifications.horse_identity).toContain("custodian");
});
test("restored raw clarification does not restore checkbox approval or loaded source", async () => {
  mockRestore = { adapter: "ai_care_review", value: { clarifications: { instruction_conflict: "Previously clarified with owner.", horse_identity: "Previously verified with owner." }, pendingConfirmation: null } };
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  expect(screen.getByLabelText("instruction_conflict")).toHaveValue("Previously clarified with owner.");
  expect(screen.getByRole("checkbox", { name: /I verified/ })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Confirm private review — no care changes" })).toBeDisabled();
});
test.each([401,403,404])("authority %s clears private visible sources", async status => {
  render(<CareChecklistPanel horseId="horse" />); await openSources();
  api.get.mockRejectedValueOnce({ response: { status } }); await userEvent.click(screen.getByRole("button", { name: "Load current care sources" }));
  await screen.findByText(/Reopen Care to check your current access/); expect(screen.queryByText(/2 scoops in morning/)).not.toBeInTheDocument();
});
test("changed source never enables confirmation", async () => {
  const initial = api.get.getMockImplementation(); api.get.mockImplementation(path => path.endsWith("/jobs/job") ? Promise.resolve({ data: { ...copy(view), source_current: false } }) : initial(path));
  render(<CareChecklistPanel horseId="horse" />); await openReview(); expect(screen.getByRole("alert")).toHaveTextContent("original sources changed");
  expect(screen.getByRole("checkbox", { name: /I verified/ })).toBeDisabled();
});
test("context change ignores a late source response", async () => {
  let resolve; api.get.mockImplementation(() => new Promise(r => { resolve=r; })); const { rerender } = render(<CareChecklistPanel horseId="horse" />);
  await userEvent.click(screen.getByRole("button", { name: "Open private checklist preparation" })); await userEvent.click(screen.getByRole("button", { name: "Load current care sources" }));
  rerender(<CareChecklistPanel horseId="other" />); await act(async () => resolve({ data: context })); expect(screen.queryByText("Cedar: separate recorded instructions")).not.toBeInTheDocument();
});


test("unknown private review keeps its exact body for GET-only reconciliation", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  await userEvent.type(screen.getByLabelText("instruction_conflict"), "Verified both instructions with owner.");
  await userEvent.type(screen.getByLabelText("horse_identity"), "Verified actual horse with custodian.");
  await userEvent.click(screen.getByRole("checkbox", { name: /I verified/ }));
  api.post.mockRejectedValueOnce(new Error("unknown transport"));
  await userEvent.click(screen.getByRole("button", { name: "Confirm private review — no care changes" }));
  const check = await screen.findByRole("button", { name: "Check original private review receipt" });
  const body = api.post.mock.calls[0][1];
  expect(mockRecovery.ai_care_review.value.pendingConfirmation.body).toEqual(body);
  expect(screen.getByRole("button", { name: "Confirm private review — no care changes" })).toBeDisabled();
  api.get.mockResolvedValueOnce({ data: { receipt: { state: "completed", job_id: "job", request_id: body.request_id, output_version: body.expected_output_version, effect: "private_review_only", message: "Private review retained." } } });
  await userEvent.click(check); await screen.findByText("Private review retained.");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.at(-1)[0]).toBe(`/ai/care-checklists/horse/jobs/job/reviews/${body.request_id}`);
  expect(mockRecovery.ai_care_review.value.pendingConfirmation).toBeNull();
});

test("retained reviewed clarifications reopen as history without fresh authority", async () => {
  const original = api.get.getMockImplementation();
  api.get.mockImplementation(path => path.endsWith("/jobs/job") ? Promise.resolve({ data: { ...copy(view), review_receipt: { message: "Private review retained." }, reviewed_clarifications: { instruction_conflict: "Owner confirmed the original instruction." } } }) : original(path));
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  expect(screen.getByText("Owner confirmed the original instruction.")).toBeInTheDocument();
  expect(screen.getByText("Historical review only; current instructions still govern care.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Confirm private review — no care changes" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

// FF-08-R007 (#1700): what this checklist never reads is named, and the model's withheld lines read as withheld.
const NOTE = "This checklist doesn't read these and chose nothing for them. Record them from their own source.";
const WITHHELD = "An AI line that named a number or an amount is not shown. Amounts come only from a recorded source.";
async function openWith(extra) {
  api.get.mockImplementation(async path => {
    if (path.endsWith("/context")) return { data: copy(context) };
    if (path.endsWith("/photos")) return { data: { photos: [] } };
    if (path.endsWith("/jobs")) return { data: { jobs: [{ id: "job", created_at: null }] } };
    if (path.endsWith("/jobs/job")) return { data: { ...copy(view), ...extra } };
    throw new Error("Unplanned path " + path);
  });
  render(<CareChecklistPanel horseId="horse" />);
  await openSources(); await userEvent.click(screen.getByRole("button", { name: /Open checklist 1/ }));
  await userEvent.click(screen.getByRole("button", { name: "Reload this private proposal" }));
  await screen.findByText("AI-curated preparation proposal — not applied care");
}

test("the sources this checklist never reads are listed by name when the read names them", async () => {
  await openWith({ not_sources: [{ id: "medication", label: "Medication orders and doses", note: NOTE },
                                 { id: "supplements", label: "Supplements", note: NOTE }] });
  const list = screen.getByRole("list", { name: "This checklist doesn't read these" });
  expect(list).toHaveTextContent(`Medication orders and doses. ${NOTE}`);
  expect(list).toHaveTextContent(`Supplements. ${NOTE}`);
});

test("a withheld AI line reads as withheld, never as an AI question or concern", async () => {
  await openWith({ withheld_text: WITHHELD, withheld_lines: 2,
                   proposal: { ...copy(view.proposal), items: [{ sources: [source, legacy], questions: [WITHHELD, "Which instruction is current?"] }],
                               conflicts: [WITHHELD] } });
  expect(screen.getAllByText(WITHHELD)).toHaveLength(2);
  expect(screen.queryByText(`Unverified AI question: ${WITHHELD}`)).toBeNull();
  expect(screen.queryByText(`Unverified AI concern: ${WITHHELD}`)).toBeNull();
  expect(screen.getByText("Unverified AI question: Which instruction is current?")).toBeInTheDocument();
  // the reader is told how many AI lines were left out and why, never the lines (lead, #1700, 24 Nov 06:56Z)
  expect(screen.getByText("2 AI lines were left out because they name a number or an amount.")).toBeInTheDocument();
});

test("with the switch on and nothing withheld, no count is shown", async () => {
  await openWith({ withheld_text: WITHHELD, withheld_lines: 0 });
  expect(screen.queryByText(/left out because/)).toBeNull();
});

test("one withheld AI line is counted in the singular", async () => {
  await openWith({ withheld_text: WITHHELD, withheld_lines: 1,
                   proposal: { ...copy(view.proposal), conflicts: [WITHHELD] } });
  expect(screen.getByText("1 AI line was left out because it names a number or an amount.")).toBeInTheDocument();
});

test("with the switch off the read names no gaps and its lines read as before", async () => {
  await openWith({});
  expect(screen.queryByRole("list", { name: "This checklist doesn't read these" })).toBeNull();
  expect(screen.getByText("Unverified AI question: Which instruction is current?")).toBeInTheDocument();
  expect(screen.getByText("Unverified AI concern: Amounts disagree")).toBeInTheDocument();
  expect(screen.queryByText(/is not shown/)).toBeNull();
  expect(screen.queryByText(/left out because/)).toBeNull();
});
