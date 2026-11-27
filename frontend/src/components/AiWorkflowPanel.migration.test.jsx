import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockRecovery;
const mockPreserve = jest.fn(); const mockComplete = jest.fn();
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => { mockRecovery = options; return { ready: true, preserve: mockPreserve, complete: mockComplete, guardLeave: fn => fn() }; } }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <p>Private recovery available</p> }));
const job = { id: "care-job", output_version: "a".repeat(64), draft_result: { review_summary: "The source lists three horses.",
  review_questions: ["Does the amount mean scoops or pounds?"], care_evidence: { observations: [
    { text: "Valencia, grain, 1", horse_text: "Valencia", uncertainties: ["Unit unclear"] },
    { text: "Clover, hay, free access" }, { text: "Ladybug, grain, 2" }], care_performed: false } } };
const source = (extra = {}) => ({ id: "source1", client_id: "client1", label: "Feed board", source_type: "care_evidence", version: "v1", state: "ready", attempt_count: 1,
  capabilities: { can_generate: false, can_clarify: true, can_cancel: true }, job, ...extra });
const workflow = (extra = {}) => ({ id: "w1", title: "Supplied migration", revision: 1, sources: [source()], units: [], capabilities: {}, ...extra });
let current;
const result = (body, w, state = "completed") => ({ data: { workflow: w, command: { request_id: body.request_id, action: body.action || "create", state } } });
async function open() { render(<AiWorkflowPanel guidedMigration />); fireEvent.click(screen.getByText("Open private workflows")); fireEvent.click(await screen.findByRole("button", { name: /Open Supplied migration/ })); await screen.findByRole("heading", { name: "Supplied migration" }); }
beforeEach(() => { jest.clearAllMocks(); current = workflow(); mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true);
  api.get.mockImplementation(async path => ({ data: path === "/ai/workflows" ? { workflows: [current] } : { workflow: current } }));
  api.post.mockImplementation(async (_path, body) => result(body, { ...current, revision: 2 })); });

test("guided entry states formats and inbox boundary with only the capabilities read, then creates only a private two-source workspace", async () => {
  render(<AiWorkflowPanel guidedMigration />);
  expect(screen.getByText(/Inbox search is unavailable here/)).toHaveTextContent("requires a separately authorized connection");
  expect(screen.queryByRole("button", { name: /connect.*inbox/i })).not.toBeInTheDocument();
  // FF-05-R005: the guide asks the server once whether inbox search can be offered; nothing else is read or sent.
  expect(api.get.mock.calls).toEqual([["/inbox/gmail/capabilities"]]); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Open private workflows")); fireEvent.click(await screen.findByText("New workflow"));
  expect(screen.getAllByLabelText("Source label").map(node => node.value)).toEqual(["Handwritten feed board", "Care spreadsheet"]);
  fireEvent.change(screen.getByLabelText("Workflow name"), { target: { value: "Bring in care records" } });
  api.post.mockRejectedValueOnce(new Error("unknown")); fireEvent.click(screen.getByText("Create private workflow"));
  await screen.findByText(/outcome could not be confirmed/);
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.post.mock.calls[0][0]).toBe("/ai/workflows");
  expect(api.post.mock.calls[0][1].sources.map(s => s.source_type)).toEqual(["care_evidence", "care_evidence"]);
});

test("care sources render all three reviewable rows and questions without official-save or completion choices", async () => {
  await open(); const review = within(screen.getByRole("region", { name: "Migration assistant response" }));
  expect(review.getByText("Valencia, grain, 1")).toBeInTheDocument(); expect(review.getByText("Clover, hay, free access")).toBeInTheDocument(); expect(review.getByText("Ladybug, grain, 2")).toBeInTheDocument();
  expect(review.getByText(/Does the amount/)).toBeInTheDocument(); expect(review.getByText(/does not select a horse/)).toBeInTheDocument();
  expect(screen.queryByLabelText(/for official save/)).not.toBeInTheDocument(); expect(screen.getByText("Review selected items")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
});

test("a deliberate clarification binds exact source/output and retains command before POST", async () => {
  await open(); expect(screen.getByText("Ask follow-up for Feed board")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Clarification for Feed board"), { target: { value: "Those amounts are scoops." } });
  expect(api.post).not.toHaveBeenCalled(); fireEvent.click(screen.getByText("Ask follow-up for Feed board"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ action: "clarify", payload: { source_slot_id: "source1", expected_source_version: "v1", expected_output_version: job.output_version, clarification: "Those amounts are scoops." } });
  expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
  await waitFor(() => expect(screen.getByLabelText("Clarification for Feed board")).toHaveValue(""));
});

test("lost response and restore preserve the exact clarification and only query its receipt", async () => {
  await open(); api.post.mockRejectedValueOnce(new Error("lost")); fireEvent.change(screen.getByLabelText("Clarification for Feed board"), { target: { value: "Keep name uncertain." } }); fireEvent.click(screen.getByText("Ask follow-up for Feed board"));
  await screen.findByText(/outcome could not be confirmed/); const saved = JSON.parse(JSON.stringify(mockRecovery.value)); const body = api.post.mock.calls[0][1];
  act(() => mockRecovery.onRestore(saved)); expect(screen.getByText("Ask follow-up for Feed board")).toBeDisabled();
  api.get.mockRejectedValueOnce({ response: { status: 404 } }); fireEvent.click(screen.getByText("Check clarify receipt")); await screen.findByText(/original receipt is unavailable/);
  expect(api.post).toHaveBeenCalledTimes(1); expect(mockRecovery.value.attempts["generate:source1"].body).toEqual(body);
});

test("private durability failure blocks clarification", async () => {
  await open(); mockPreserve.mockRejectedValueOnce(new Error("full")); fireEvent.change(screen.getByLabelText("Clarification for Feed board"), { target: { value: "Scoops." } }); fireEvent.click(screen.getByText("Ask follow-up for Feed board"));
  await screen.findByText(/Nothing was submitted/); expect(api.post).not.toHaveBeenCalled();
});

test("held or exhausted source cannot start a follow-up", async () => {
  current = workflow({ sources: [source({ state: "outcome_unknown", attempt_count: 3, capabilities: { can_generate: false, can_clarify: false } })] }); await open();
  expect(screen.queryByText("Ask follow-up for Feed board")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test("prior responses and the bounded context remain distinctly visible", async () => {
  current = workflow({ sources: [source({ conversation: [{ job_id: "prior", job, clarification: "Use scoops.", context_excerpt: "Previous reply excerpt" }] })] }); await open();
  expect(screen.getByText("Earlier response and clarification 1")).toBeInTheDocument(); expect(screen.getByText("Your clarification: Use scoops.")).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Previous migration response" })).toBeInTheDocument(); expect(screen.getByText("Previous reply excerpt")).toBeInTheDocument();
});

test.each([["care.csv", "text/csv"], ["feedboard.JPG", "image/jpeg"]])("supplied %s uses the existing explicit upload path", async (name, mime) => {
  current = workflow({ sources: [source({ state: "empty", attempt_count: 0, job: null, capabilities: { can_generate: true } })] }); await open(); api.post.mockRejectedValueOnce(new Error("synthetic admission stop"));
  fireEvent.change(screen.getByLabelText("File for Feed board"), { target: { files: [new File(["source"], name)] } }); fireEvent.click(screen.getByText("Request extraction")); await screen.findByText(/source upload did not finish/);
  expect(api.post.mock.calls[0][1]).toMatchObject({ source_type: "care_evidence", mime_type: mime }); expect(api.post).toHaveBeenCalledTimes(1);
});

test("native spreadsheet is held locally with an honest CSV instruction and no upload", async () => {
  current = workflow({ sources: [source({ state: "empty", attempt_count: 0, job: null, capabilities: { can_generate: true } })] }); await open();
  fireEvent.change(screen.getByLabelText("File for Feed board"), { target: { files: [new File(["source"], "records.xlsx")] } }); fireEvent.click(screen.getByText("Request extraction"));
  await screen.findByText(/original file has not been uploaded/); expect(api.post).not.toHaveBeenCalled();
});

test("privacy seal removes source conversation and ignores a late response", async () => {
  await open(); let resolve; api.post.mockReturnValueOnce(new Promise(yes => { resolve = yes; }));
  fireEvent.change(screen.getByLabelText("Clarification for Feed board"), { target: { value: "Private clarification" } }); fireEvent.click(screen.getByText("Ask follow-up for Feed board")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const body = api.post.mock.calls[0][1]; act(() => mockRecovery.onLock()); await act(async () => resolve(result(body, workflow())));
  expect(screen.getByText(/private workflow is locked/)).toBeInTheDocument(); expect(screen.queryByText("Valencia, grain, 1")).not.toBeInTheDocument();
});

test("when the vet's name is asked for, the clarification box says it goes to AI, and an earlier answer is offered on the new draft", async () => {
  const unread = { care_evidence: { observations: [], certificate: { type: "coggins", veterinarian_name: null, veterinarian_name_clear: false } }, review_questions: [] };
  const earlier = { id: "job0", output_version: "c".repeat(64), status: "draft_ready", draft_result: unread, certificate_answer: { veterinarian_name: "Dr. Pell", entry: "typed" } };
  current = workflow({ sources: [source({ job: { ...job, id: "job2", draft_result: unread }, conversation: [{ job_id: "job0", job: earlier, clarification: "Which horse?", context_excerpt: "" }] })] });
  await open();
  expect(screen.getByText(/put the vet's name in the box above/)).toBeInTheDocument();
  expect(screen.getByTestId("certificate-vet-name-job2-input")).toHaveValue("Dr. Pell");
});

test("no vet's name asked for, no such line", async () => {
  await open();
  expect(screen.queryByText(/put the vet's name in the box above/)).not.toBeInTheDocument();
});

test("once the certificate's name is on the horse's documents, the box and its warning give way to which name it was", async () => {
  const unread = { care_evidence: { observations: [], certificate: { type: "coggins", veterinarian_name: null, veterinarian_name_clear: false } }, review_questions: [] };
  current = workflow({ sources: [source({ job: { ...job, id: "job3", draft_result: unread, certificate_filed: { document_id: "hdoc_1", veterinarian_name: "Dr. Pell" } } })] });
  await open();
  expect(screen.getByTestId("certificate-vet-name-job3")).toHaveTextContent("Dr. Pell, is on the horse's documents");
  expect(screen.queryByText(/put the vet's name in the box above/)).not.toBeInTheDocument();
});
