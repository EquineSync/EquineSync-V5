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
  await userEvent.click(screen.getByRole("button", { name: "Open Private Checklist Preparation" }));
  await userEvent.click(screen.getByRole("button", { name: "Load Current Care Sources" }));
  await screen.findByText("Cedar: separate recorded instructions");
}
async function openReview() {
  await openSources(); await userEvent.click(screen.getByRole("button", { name: /Open Checklist 1/ }));
  await userEvent.click(screen.getByRole("button", { name: "Reload This Private Proposal" }));
  await screen.findByText("Photo observations — uncertain, not horse identification");
}

test("before it opens, the panel says typed notes and added details go to the AI provider as written", () => {
  render(<CareChecklistPanel horseId="horse" />);
  expect(screen.getByText("Notes typed into these care sources, and any details you add below, are sent to the AI provider exactly as written. The AI may quote them, but it never adds an amount.", { selector: "p" })).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "AI care checklist preparation" })).toHaveTextContent(/record care as performed\.\s*Notes typed into these care sources/);
  expect(screen.getByRole("button", { name: "Open Private Checklist Preparation" })).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});
test.each(["rider", "groom", "trainer", "horse_owner"])("%s never mounts protected recovery or API", role => {
  mockUser.role = role; render(<CareChecklistPanel horseId="horse" />); expect(api.get).not.toHaveBeenCalled(); expect(mockRecovery).toEqual({});
});
test("explicit reads keep distinct sources and do not generate", async () => {
  render(<CareChecklistPanel horseId="horse" />); expect(api.get).not.toHaveBeenCalled(); await openSources();
  expect(screen.getByText(/2 scoops in morning/)).toBeInTheDocument(); expect(screen.getByText(/amount_value/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled(); expect(screen.getByRole("link", { name: "AI Assistant" })).toHaveAttribute("href", "/ai-automation");
  expect(screen.getByRole("button", { name: "Generate Private Checklist Proposal" })).toBeDisabled();
});
test("single generation preserves original request before POST and reopens receipt", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openSources();
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Recorded feeding/ }));
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Legacy feeding/ }));
  await userEvent.selectOptions(screen.getByLabelText("Photo extraction"), "photo");
  await userEvent.click(screen.getByRole("button", { name: "Generate Private Checklist Proposal" }));
  await screen.findByText("Private proposal ready. Review its sources and required clarifications.");
  expect(api.post).toHaveBeenCalledTimes(1);
  const body = api.post.mock.calls[0][1]; expect(body.source_ids).toEqual([source.id, legacy.id]); expect(body.photo_output_version).toBe("c".repeat(64));
  expect(mockPreserve.mock.calls[0][0].pendingCreate.body).toEqual(body);
  expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
  expect(mockRecovery.ai_care_intake.value.pendingCreate).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Start Another Checklist" }));
  expect(mockComplete).toHaveBeenCalledTimes(1); expect(mockRecovery.ai_care_intake.value.sourceIds).toEqual([]);
});
test("unknown generation retains exact body and performs GET-only reconciliation", async () => {
  api.post.mockRejectedValueOnce(new Error("unknown")); render(<CareChecklistPanel horseId="horse" />); await openSources();
  await userEvent.click(screen.getByRole("checkbox", { name: /Select Recorded feeding/ }));
  await userEvent.click(screen.getByRole("button", { name: "Generate Private Checklist Proposal" }));
  const check = await screen.findByRole("button", { name: "Check Original Generation Receipt" });
  const body = api.post.mock.calls[0][1]; await userEvent.click(check);
  await screen.findByText("Private proposal ready. Review its sources and required clarifications.");
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get.mock.calls.some(([path]) => path.endsWith(body.request_id))).toBe(true);
});
test("conflict and ambiguous photo block until fresh explicit private confirmation", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  const confirm = screen.getByRole("button", { name: "Confirm Private Review — No Care Changes" }); expect(confirm).toBeDisabled();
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
  expect(screen.getByRole("button", { name: "Confirm Private Review — No Care Changes" })).toBeDisabled();
});
test.each([401,403,404])("authority %s clears private visible sources", async status => {
  render(<CareChecklistPanel horseId="horse" />); await openSources();
  api.get.mockRejectedValueOnce({ response: { status } }); await userEvent.click(screen.getByRole("button", { name: "Load Current Care Sources" }));
  await screen.findByText(/Reopen Care to check your current access/); expect(screen.queryByText(/2 scoops in morning/)).not.toBeInTheDocument();
});
test("changed source never enables confirmation", async () => {
  const initial = api.get.getMockImplementation(); api.get.mockImplementation(path => path.endsWith("/jobs/job") ? Promise.resolve({ data: { ...copy(view), source_current: false } }) : initial(path));
  render(<CareChecklistPanel horseId="horse" />); await openReview(); expect(screen.getByRole("alert")).toHaveTextContent("original sources changed");
  expect(screen.getByRole("checkbox", { name: /I verified/ })).toBeDisabled();
});
test("context change ignores a late source response", async () => {
  let resolve; api.get.mockImplementation(() => new Promise(r => { resolve=r; })); const { rerender } = render(<CareChecklistPanel horseId="horse" />);
  await userEvent.click(screen.getByRole("button", { name: "Open Private Checklist Preparation" })); await userEvent.click(screen.getByRole("button", { name: "Load Current Care Sources" }));
  rerender(<CareChecklistPanel horseId="other" />); await act(async () => resolve({ data: context })); expect(screen.queryByText("Cedar: separate recorded instructions")).not.toBeInTheDocument();
});


test("unknown private review keeps its exact body for GET-only reconciliation", async () => {
  render(<CareChecklistPanel horseId="horse" />); await openReview();
  await userEvent.type(screen.getByLabelText("instruction_conflict"), "Verified both instructions with owner.");
  await userEvent.type(screen.getByLabelText("horse_identity"), "Verified actual horse with custodian.");
  await userEvent.click(screen.getByRole("checkbox", { name: /I verified/ }));
  api.post.mockRejectedValueOnce(new Error("unknown transport"));
  await userEvent.click(screen.getByRole("button", { name: "Confirm Private Review — No Care Changes" }));
  const check = await screen.findByRole("button", { name: "Check Original Private Review Receipt" });
  const body = api.post.mock.calls[0][1];
  expect(mockRecovery.ai_care_review.value.pendingConfirmation.body).toEqual(body);
  expect(screen.getByRole("button", { name: "Confirm Private Review — No Care Changes" })).toBeDisabled();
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
  expect(screen.getByRole("button", { name: "Confirm Private Review — No Care Changes" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});


// FF-08-R007 (#1700, the lead's ruling (c)): what this checklist never reads is named; with the switch on the model only
// points, and the screen says the app's own sentence for each kind beside the barn's own words.
const NOTE = "This checklist doesn't read these and chose nothing for them. Record them from their own source.";
const MODEL = "MODEL WROTE THIS: give her 7 mL";
const PHOTO_NOTE = "Its observations, written by the photo extraction, were sent with this selection but are not shown here. Review them in AI Assistant.";
async function openWith(extra) {
  api.get.mockImplementation(async path => {
    if (path.endsWith("/context")) return { data: copy(context) };
    if (path.endsWith("/photos")) return { data: { photos: [] } };
    if (path.endsWith("/jobs")) return { data: { jobs: [{ id: "job", created_at: null }] } };
    if (path.endsWith("/jobs/job")) return { data: { ...copy(view), ...extra } };
    throw new Error("Unplanned path " + path);
  });
  render(<CareChecklistPanel horseId="horse" />);
  await openSources(); await userEvent.click(screen.getByRole("button", { name: /Open Checklist 1/ }));
  await userEvent.click(screen.getByRole("button", { name: "Reload This Private Proposal" }));
  await screen.findByText("AI-curated preparation proposal — not applied care");
}
const scoops = { source_id: "legacy:feeding", field: "text", start: 0, end: 8 };   // "2 scoops"
const pointed = (proposal = {}) => ({
  model_text_shown: false,
  not_sources: [{ id: "medication", label: "Medication orders and doses", note: NOTE }],
  original: { ...copy(view.original), photo: { job_id: "photo", label: "Private photo extraction", as_of: null, note: PHOTO_NOTE } },
  proposal: { items: [{ source_ids: [source.id, legacy.id], stage: "preparation", sources: [source, legacy] }],
              findings: [{ kind: "conflict", source_ids: [source.id, legacy.id], sources: [source, legacy], span: scoops },
                         { kind: "unclear", source_ids: [legacy.id], sources: [legacy], span: null },
                         { kind: "missing_detail", source_ids: [source.id], sources: [source], span: null }],
              answer_checked: true, findings_not_shown: false, source_references_valid: true, ...proposal },
});

test("the sources this checklist never reads are listed by name when the read names them", async () => {
  await openWith({ not_sources: [{ id: "medication", label: "Medication orders and doses", note: NOTE },
                                 { id: "supplements", label: "Supplements", note: NOTE }] });
  const list = screen.getByRole("list", { name: "This checklist doesn't read these" });
  expect(list).toHaveTextContent(`Medication orders and doses. ${NOTE}`);
  expect(list).toHaveTextContent(`Supplements. ${NOTE}`);
});

test("each kind of finding reads as the app's own sentence beside the barn's own words", async () => {
  await openWith(pointed());
  expect(screen.getByText("These two instructions may conflict.")).toBeInTheDocument();
  expect(screen.getByText("This instruction may be unclear:")).toBeInTheDocument();
  expect(screen.getByText("A detail may be missing here:")).toBeInTheDocument();
  const conflict = screen.getByText("These two instructions may conflict.").closest("div");
  expect(conflict).toHaveTextContent("2 scoops in morning");   // the barn's legacy note, as recorded
  expect(conflict).toHaveTextContent("amount_value");          // and the recorded feeding fields
});

test("a span is highlighted in the barn's own text, and said in words too", async () => {
  await openWith(pointed());
  const marks = document.querySelectorAll("mark");
  expect(marks).toHaveLength(1);
  expect(marks[0]).toHaveTextContent(/^2 scoops$/);
  expect(marks[0].closest("p")).toHaveTextContent("Instruction: 2 scoops in morning (The part marked: “2 scoops”.)");
});

test("offsets count characters, as the server does", async () => {
  const horse = { ...legacy, values: { text: "\u{1F434} 2 scoops in morning" } };
  await openWith(pointed({ findings: [{ kind: "unclear", source_ids: [legacy.id], sources: [horse],
                                        span: { source_id: legacy.id, field: "text", start: 2, end: 10 } }] }));
  expect(document.querySelector("mark")).toHaveTextContent(/^2 scoops$/);
});

test("nothing the model wrote reaches the screen, wherever a view carried it", async () => {
  await openWith(pointed({
    items: [{ source_ids: [source.id], stage: "preparation", sources: [source], questions: [MODEL] }],
    findings: [{ kind: "unclear", source_ids: [legacy.id], sources: [legacy], span: null, note: MODEL, text: MODEL },
               { kind: MODEL, source_ids: [legacy.id], sources: [legacy], span: null }],
    conflicts: [MODEL], ambiguities: [MODEL], missing_information: [MODEL], questions: [MODEL], review_summary: MODEL,
  }));
  expect(document.body.textContent).not.toContain(MODEL);
  expect(document.body.textContent).not.toContain("7 mL");
  expect(screen.queryByText(/Unverified AI/)).toBeNull();
  expect(screen.getAllByText("This instruction may be unclear:")).toHaveLength(1);   // the unknown kind shows nothing
});

test("the photo is shown by reference, never its observations", async () => {
  await openWith(pointed());
  expect(document.body.textContent).toContain(PHOTO_NOTE);
  expect(screen.getByText("Photo extraction — not horse identification")).toBeInTheDocument();
  expect(document.body.textContent).not.toContain("C? 2 scoops");
  expect(screen.queryByText("Photo observations — uncertain, not horse identification")).toBeNull();
});

test("an answer the server could not check shows none of it, and says so", async () => {
  await openWith(pointed({ items: [], findings: [], answer_checked: false, source_references_valid: false }));
  expect(screen.getByRole("alert")).toHaveTextContent("The AI answer could not be checked, so none of it is shown. The clarifications below are the app's own.");
  expect(screen.queryByText(/cites unavailable sources/)).toBeNull();
  expect(screen.getByRole("checkbox", { name: /I verified/ })).toBeDisabled();
});

test("findings the server dropped are said to be dropped, never shown or counted", async () => {
  await openWith(pointed({ findings_not_shown: true }));
  expect(screen.getByText("Some AI findings could not be checked and are not shown.")).toBeInTheDocument();
});

test("a count of dropped findings, if a view carried one, is not printed", async () => {
  await openWith(pointed({ findings_not_shown: 7 }));
  expect(screen.queryByText(/could not be checked/)).toBeNull();
  expect(document.body.textContent).not.toMatch(/\b7\b/);
});

test("with nothing dropped, no count is shown", async () => {
  await openWith(pointed());
  expect(screen.queryByText(/could not be checked/)).toBeNull();
});

test("an item the server dropped leaves the proposal unconfirmable, in words", async () => {
  await openWith(pointed({ source_references_valid: false }));
  expect(screen.getByRole("alert")).toHaveTextContent("An AI checklist item could not be checked, so this proposal cannot be confirmed.");
  expect(screen.getByRole("checkbox", { name: /I verified/ })).toBeDisabled();
});

test("with the switch off the read names no gaps and its lines read as before", async () => {
  await openWith({});
  expect(screen.queryByRole("list", { name: "This checklist doesn't read these" })).toBeNull();
  expect(screen.getByText("Unverified AI question: Which instruction is current?")).toBeInTheDocument();
  expect(screen.getByText("Unverified AI concern: Amounts disagree")).toBeInTheDocument();
  expect(screen.getByText("Photo observations — uncertain, not horse identification")).toBeInTheDocument();
  expect(screen.queryByText(/may conflict|may be unclear|may be missing/)).toBeNull();
  expect(document.querySelector("mark")).toBeNull();
});

test("a span past the end of the text is not highlighted", async () => {
  await openWith(pointed({ findings: [{ kind: "unclear", source_ids: [legacy.id], sources: [legacy],
                                        span: { source_id: legacy.id, field: "text", start: 9, end: 40 } }] }));
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.getByText("This instruction may be unclear:")).toBeInTheDocument();   // the finding, without a highlight
});

test("a span that ends at the end of the barn's text is highlighted", async () => {
  await openWith(pointed({ findings: [{ kind: "unclear", source_ids: [legacy.id], sources: [legacy],
                                        span: { source_id: legacy.id, field: "text", start: 12, end: 19 } }] }));
  expect(document.querySelector("mark")).toHaveTextContent(/^morning$/);
});

test("a span is highlighted only in the source it names, when both sources have that field", async () => {
  const other = { id: "legacy:other", label: "Other legacy feeding", values: { text: "3 scoops at night" }, as_of: null };
  await openWith(pointed({ findings: [{ kind: "conflict", source_ids: [legacy.id, other.id], sources: [legacy, other], span: scoops }] }));
  const marks = document.querySelectorAll("mark");
  expect(marks).toHaveLength(1);
  expect(marks[0]).toHaveTextContent(/^2 scoops$/);
});

// The lead, #1700, 28 Nov 17:40Z: a span's field is labelled from the app's own table, keyed by the checked value,
// never from the string itself.
test("a span's field is labelled from the app's own table", async () => {
  const feeding = { ...source, values: { ...source.values, prep_instructions: "Soak the beet pulp overnight" } };
  await openWith(pointed({ findings: [{ kind: "unclear", source_ids: [source.id], sources: [feeding],
                                        span: { source_id: source.id, field: "prep_instructions", start: 0, end: 4 } }] }));
  expect(document.querySelector("mark").closest("p")).toHaveTextContent(/^Preparation instructions: Soak the beet pulp overnight/);
});

test("a field the app has no label for is marked without a label, never with its own name", async () => {
  const odd = { ...legacy, values: { text: "2 scoops in morning", "Give her 7 mL": "2 scoops in morning" } };
  await openWith(pointed({ findings: [{ kind: "unclear", source_ids: [legacy.id], sources: [odd],
                                        span: { source_id: legacy.id, field: "Give her 7 mL", start: 0, end: 8 } }] }));
  const line = document.querySelector("mark").closest("p");
  expect(line).toHaveTextContent(/^2 scoops in morning \(The part marked: “2 scoops”\.\)$/);
  expect(line.textContent).not.toContain("Give her");
});
