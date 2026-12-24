jest.mock("../hooks/useCareRead",()=>({__esModule:true,default:()=>require("../lib/api").api.get}));
// G1 A13: passport, reasoned corrections with the prior value, and duplicate reconciliation with a reason.
import React from "react";
const mockCareExecute = jest.fn();
const mockEditors = {};   // each editor's options, so a test can complete a receipt the way a recovery after a reload does
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => (mockEditors[options.name] = options, {
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import HorseIdentityPanel, { urgentChangeSentence } from "./HorseIdentityPanel";

const identity = (over = {}) => ({
  horse: { id: "h1", name: "Comet", breed: "Warmblood", microchip_number: "985", tattoo_number: null, registry_numbers: ["KWPN 1"], lifecycle_state: null },
  identity_fields: ["name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number", "registry_numbers", "date_of_birth", "sex"],
  passport: null,
  corrections: [{ id: "c1", updates: { breed: "Warmblood" }, previous: { breed: "Thoroughbred" }, reason: "Registry paper checked", created_at: "2026-09-20", created_by_name: "Ada" }],
  merged_from: [],
  merged_into: null,
  duplicate_candidates: [{ id: "h2", name: "Comet", breed: "Warmblood", match: "name" }],
  ...over,
});

function mockLoads(payload) {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/identity") return Promise.resolve({ data: payload });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }, { id: "h2", name: "Comet" }, { id: "h3", name: "Star" }] });
    return Promise.resolve({ data: [] });
  });
}

test("shows identity, a correction with its prior value, and records a new correction with a reason", async () => {
  mockLoads(identity());
  api.post.mockResolvedValue({ data: {} });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-identity-microchip_number")).toHaveTextContent("985");
  expect(screen.getByTestId("horse-identity-registry_numbers")).toHaveTextContent("KWPN 1");
  expect(screen.getByTestId("horse-correction-c1")).toHaveTextContent("Thoroughbred");
  expect(screen.getByTestId("horse-correction-c1")).toHaveTextContent("Warmblood");
  expect(screen.getByTestId("horse-passport-empty")).toBeInTheDocument();

  await userEvent.selectOptions(screen.getByTestId("horse-correction-field"), "tattoo_number");
  await userEvent.type(screen.getByTestId("horse-correction-value"), "T-77");
  expect(screen.getByTestId("horse-correction-submit")).toBeDisabled();
  await userEvent.type(screen.getByTestId("horse-correction-reason"), "Lip tattoo read at the vet check");
  await userEvent.click(screen.getByTestId("horse-correction-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", { reason: "Lip tattoo read at the vet check", updates: { tattoo_number: "T-77" }, evidence_url: null }));
});

test("records a passport and reconciles a likely duplicate with a reason", async () => {
  mockLoads(identity());
  api.post.mockResolvedValue({ data: {} });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-passport-edit"));
  await userEvent.type(screen.getByTestId("horse-passport-input-passport_number"), "P-123");
  await userEvent.click(screen.getByTestId("horse-passport-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", expect.objectContaining({ passport_number: "P-123" })));

  await userEvent.click(screen.getByTestId("horse-duplicate-candidate-h2"));
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Entered twice at intake");
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("merge", { source_horse_id: "h2", reason: "Entered twice at intake" }));
});

test("a merged profile shows where it went and offers no writes", async () => {
  mockLoads(identity({ horse: { id: "h1", name: "Comet", lifecycle_state: "merged" }, merged_into: { target_horse_id: "h9", target_horse_name: "Comet (kept)", reason: "Duplicate", created_at: "2026-09-21" }, duplicate_candidates: [] }));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-identity-merged-banner")).toHaveTextContent("Comet (kept)");
  expect(screen.queryByTestId("horse-passport-edit")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-correction-submit")).not.toBeInTheDocument();
});

test("C81: the merge sends the version the person previewed", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 2 }, refused: [], version: "v7" } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-preview");
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("merge", { source_horse_id: "h2", reason: "Twice", preview_version: "v7" }));
});

test("C99: the preview says when the duplicate's owner comes across", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v1", owner_comes_across: true } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect(await screen.findByTestId("merge-owner-comes-across")).toBeInTheDocument();
});

test("the preview names a meal whose hay instruction stays on the old profile, so nobody feeds it twice", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  const same_work = { will_end: [], older_feed_tasks: 0, check: [
    { kind: "recurring", why: "hay_instruction_stays", meal: "morning" }, { kind: "recurring", why: "differs", title: "Hose" }] };
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v1", same_work } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect(await screen.findByTestId("merge-hay-instruction-stays")).toHaveTextContent(
    "Both profiles have their own feed task for the morning meal, and one of them follows a hay instruction. The other "
    + "profile's stays on the old profile with its planned feedings, so after the merge check this horse isn't fed twice.");
});

test("C81: the merge waits for the preview, and goes ahead if the server offers none", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  let answer;
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? new Promise((resolve, reject) => { answer = { resolve, reject }; }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
  answer.reject({ response: { status: 404 } });
  await waitFor(() => expect(screen.getByTestId("horse-reconcile-submit")).toBeEnabled());
});

test("C81: a refused merge reads the preview again, so the next try carries what changed", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  let version = "v1";
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 2 }, refused: [], version } }) : real(url)));
  mockCareExecute.mockResolvedValueOnce(null);
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-preview");
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  version = "v2";
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.includes("merge-preview"))).toHaveLength(2));
  await screen.findByTestId("merge-preview");
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenLastCalledWith("merge", { source_horse_id: "h2", reason: "Twice", preview_version: "v2" }));
});

test("C81: while a run is moving records the panel drives it, and a finished one says what was left", async () => {
  mockLoads(identity({ merge_run: { id: "r1", state: "running", moved: 200, left: 0 } }));
  api.post.mockResolvedValueOnce({ data: { id: "r1", state: "completed_with_items_left", moved: 240, left: 2 } });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("merge-run-status")).toHaveTextContent("Moving records: 200 so far");
  await waitFor(() => expect(screen.getByTestId("merge-run-status")).toHaveTextContent("Records moved: 240. 2 stayed on the old profile"));
  expect(api.post).toHaveBeenCalledWith("/horses/h1/merge-runs/r1/continue");
});

test("C81: a pass that fails offers Continue, and a finished run isn't driven", async () => {
  mockLoads(identity({ merge_run: { id: "r1", state: "running", moved: 1, left: 0 } }));
  api.post.mockReset();
  api.post.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: { id: "r1", state: "completed", moved: 3, left: 0 } });
  const { unmount } = render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("merge-run-continue"));
  await waitFor(() => expect(screen.getByTestId("merge-run-status")).toHaveTextContent("Records moved: 3."));
  unmount();
  api.post.mockReset();
  mockLoads(identity({ merge_run: { id: "r2", state: "completed", moved: 3, left: 0 } }));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("merge-run-status")).toHaveTextContent("Records moved: 3.");
  expect(api.post).not.toHaveBeenCalled();
});

test("C93: the preview says what stays on the old profile, and that it stays linked from this horse", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {},
    stays: { provider_visit_notes: 1 }, name_only_note: "Older records stay." } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect(await screen.findByTestId("merge-stays")).toHaveTextContent("records of work done, stay on the old profile, linked from this horse.");
  expect(screen.getByTestId("merge-stays")).not.toHaveTextContent("show on this horse");
});

test("C81: choosing a duplicate shows what the merge would move and refuse, and nothing while the server doesn't offer it", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 2 }, refused: [{ code: "open_horse_stays", message: "This profile has an open arrival or departure." }],
    running_money: { recurring_charges: 1 }, name_only_note: "Older records stay." } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect(await screen.findByTestId("merge-preview")).toHaveTextContent("Moves to this horse: 2 care.");
  expect(screen.getByTestId("merge-refused-open_horse_stays")).toBeInTheDocument();
  expect(screen.getByTestId("merge-running-money")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/merge-preview?source_horse_id=h2");
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
});


const CARE_PLAN_STAYS = "The other profile has its own care plan. It stays on the old profile with any change history, and this horse keeps its own. Compare the two before you merge. Afterwards the old plan stays readable from \"Reconciled into this profile\" on this page.";

test.each([
  ["case B (both have a plan and history)", ["horse_care_profiles", "care_instruction_heads"]],
  ["case C (this horse has a plan, the other a plan and history)", ["horse_care_profiles", "care_instruction_heads"]],
  ["both have a plan only", ["horse_care_profiles"]],
])("the preview names the other profile's care plan when it stays: %s", async (_case, kept) => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [],
    version: "v1", kept_as_they_are: kept, own_care_plan_stays: true } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect((await screen.findByTestId("merge-care-plan-stays")).textContent).toBe(CARE_PLAN_STAYS);
  expect(screen.getByTestId("merge-preview")).toHaveTextContent("Both profiles have some of the same one-per-horse records.");
});

test.each([
  ["the pair moves", { kept_as_they_are: [], own_care_plan_stays: false }],
  ["an older server that doesn't say", { kept_as_they_are: ["horse_care_profiles"] }],
])("no care-plan sentence when %s", async (_case, extra) => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 1 }, refused: [],
    version: "v1", ...extra } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-preview");
  expect(screen.queryByTestId("merge-care-plan-stays")).not.toBeInTheDocument();
});


test.each([
  [true, true, "This horse has no care plan yet, so the other profile's care plan comes across. Its change history stays on the old profile, and staff on this horse will be asked to review the plan."],
  [true, false, "This horse has no care plan yet, so the other profile's care plan comes across. Its change history stays on the old profile."],
  [false, true, "This horse has no care plan yet, so the other profile's care plan comes across, and staff on this horse will be asked to review it."],
  [false, false, "This horse has no care plan yet, so the other profile's care plan comes across."],
])("a plan coming across says so (history stays: %s, staff asked: %s)", async (history, asked, words) => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 1 }, refused: [],
    version: "v1", own_care_plan_stays: false, care_plan_comes_across: true, other_history_stays: history,
    staff_asked_to_review: asked } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  expect((await screen.findByTestId("merge-care-plan-comes-across")).textContent).toBe(words);
  expect(screen.queryByTestId("merge-care-plan-stays")).not.toBeInTheDocument();   // "keeps its own" only with a plan
});

test("the other profile's urgent change: the sentence, the tick, and the merge waits for it", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  const urgent = { change_id: "cic_1", change_version: 3, what: "feeding", reason: "Colic watch: soak all feed", changed_at: "2026-11-13" };
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v9", own_care_plan_stays: true, other_urgent_change: urgent } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  const box = await screen.findByTestId("merge-urgent-change");
  const day = new Date(2026, 10, 13).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  expect(box).toHaveTextContent(`The other profile has an urgent care change from ${day}: feeding, "Colic watch: soak all feed". It stays on the old profile with its plan, so people working on this horse's own tasks will not be asked about it. Make sure this horse's plan covers it before you merge.`);
  expect(box).toHaveTextContent("I've read the urgent change, and this horse's plan covers it.");
  const link = screen.getByTestId("merge-urgent-change-open-plan");   // something to read it in, without losing the form
  expect(link).toHaveAttribute("href", "/horses/h2?tab=care#care-plan-changes");   // lands on the plan's changes, not the tab's top
  expect(link).toHaveAttribute("target", "_blank");
  const tick = screen.getByTestId("merge-urgent-change-read");        // the tick comes before Merge in page order
  expect(tick.compareDocumentPosition(screen.getByTestId("horse-reconcile-submit")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
  await userEvent.click(screen.getByTestId("merge-urgent-change-read"));
  expect(screen.getByTestId("horse-reconcile-submit")).toBeEnabled();
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("merge", { source_horse_id: "h2", reason: "Twice", preview_version: "v9", urgent_change_read: true }));
});

test("no urgent change: no sentence, no tick, and none is sent", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v4", own_care_plan_stays: true, other_urgent_change: null } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-preview");
  expect(screen.queryByTestId("merge-urgent-change")).not.toBeInTheDocument();
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("merge", { source_horse_id: "h2", reason: "Twice", preview_version: "v4" }));
});

test("a preview read again takes the tick away, so it is given for the change now shown", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  const urgent = { change_id: "cic_1", change_version: 3, what: "feeding", reason: null, changed_at: "2026-11-13" };
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v9", other_urgent_change: urgent } }) : real(url)));
  mockCareExecute.mockResolvedValueOnce(null);   // refused once: the panel reads the preview again
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-urgent-change");
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  await userEvent.click(screen.getByTestId("merge-urgent-change-read"));
  await userEvent.click(screen.getByTestId("horse-reconcile-submit"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.includes("merge-preview"))).toHaveLength(2));
  await waitFor(() => expect(screen.getByTestId("merge-urgent-change-read")).not.toBeChecked());
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
  expect(screen.getByTestId("merge-urgent-change")).not.toHaveTextContent('feeding, "');   // no reason: no quotation
});


test("an urgent change a later one followed says so, and names the urgent one", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  const urgent = { change_id: "cic_1", change_version: 2, what: "feeding", reason: "Colic watch", changed_at: "2026-11-13", followed_by_later_change: true };
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v5", other_urgent_change: urgent } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  const box = await screen.findByTestId("merge-urgent-change");
  expect(box).toHaveTextContent('feeding, "Colic watch". A later change followed it, but staff there haven\'t all read the urgent one yet.');
});

// Care's fallback: someone on the other profile is held for an urgent change, but none is found, so the server shows its
// current routine change with urgent false. The screen must not call that change urgent (#1469 B items, 15 Nov 2026).
test("held with no urgent change to name, the sentence does not call the change shown urgent", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  const shown = { change_id: "cic_2", change_version: 4, what: "turnout", reason: "Wet field", changed_at: "2026-11-14", followed_by_later_change: true, urgent: false };
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: {}, refused: [], version: "v6", own_care_plan_stays: true, other_urgent_change: shown } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  const box = await screen.findByTestId("merge-urgent-change");
  const day = new Date(2026, 10, 14).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  expect(box).toHaveTextContent(`Staff on the other profile still have an urgent care change to read. The other profile's latest change, from ${day}, is turnout, "Wet field". The plan stays on the old profile, so people working on this horse's own tasks will not be asked about it. Read the other profile's plan and make sure this horse's plan covers it before you merge.`);
  expect(box).not.toHaveTextContent("has an urgent care change from");
  expect(box).not.toHaveTextContent("A later change followed it");
  expect(box).toHaveTextContent("I've read the other profile's care plan, and this horse's plan covers it.");
  expect(screen.getByTestId("merge-urgent-change-open-plan")).toHaveAttribute("href", "/horses/h2?tab=care#care-plan-changes");
});

test("the fallback with no date leaves the date out", () => {
  const words = urgentChangeSentence({ what: "turnout", changed_at: null, urgent: false });
  expect(words).toContain("The other profile's latest change is turnout.");
  expect(words).not.toContain("recently");
});

test("an older server with no urgent field keeps the urgent wording", () => {
  const words = urgentChangeSentence({ what: "feeding", changed_at: "2026-11-13" });
  expect(words).toMatch(/^The other profile has an urgent care change from /);
});

// The lead, 14 Nov 2026 (before promotion 78): with the switch off the merge form lays out as it did before #1469,
// the Merge button beside the two fields; with a preview the order is field, field, preview, button.
const gridChildren = () => Array.from(screen.getByTestId("horse-reconcile-source").closest("form").children);

test("with no preview (the switch off) the form is the two fields and then Merge, nothing between", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.reject({ response: { status: 404 } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url.includes("merge-preview"))).toBe(true));
  const cells = gridChildren();
  expect(cells).toHaveLength(3);
  expect(cells[0]).toContainElement(screen.getByTestId("horse-reconcile-source"));
  expect(cells[1]).toContainElement(screen.getByTestId("horse-reconcile-reason"));
  expect(cells[2]).toContainElement(screen.getByTestId("horse-reconcile-submit"));
  expect(screen.queryByTestId("merge-preview")).not.toBeInTheDocument();
});

test("with a preview the form is field, field, the preview across, then Merge", async () => {
  mockLoads(identity());
  const real = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.includes("merge-preview") ? Promise.resolve({ data: { moves: { care: 1 }, refused: [], version: "v1" } }) : real(url)));
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  const preview = await screen.findByTestId("merge-preview");
  const cells = gridChildren();
  expect(cells).toHaveLength(4);
  expect(cells[2]).toBe(preview);
  expect(preview).toHaveClass("md:col-span-3");
  expect(cells[3]).toContainElement(screen.getByTestId("horse-reconcile-submit"));
});

test("FF-06-R007: a passport whose microchip number couldn't be asked of the owner says so, and how to send it", async () => {
  const { toast } = require("sonner");
  toast.success.mockClear(); toast.warning.mockClear();
  mockLoads(identity());
  mockCareExecute.mockResolvedValue({ data: { id: "p1", identity_request: { state: "not_asked", reason: "horse_changed" } } });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-passport-edit"));
  await userEvent.type(screen.getByTestId("horse-passport-input-microchip_number"), "1");
  await userEvent.click(screen.getByTestId("horse-passport-save"));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith("Passport recorded. Its microchip number wasn't sent to the owner. To ask them, enter it as the Microchip number in the form above and choose Send to the owner."));
  expect(toast.warning).toHaveBeenCalledTimes(1);   // said once
  expect(toast.success).not.toHaveBeenCalledWith("Passport recorded");
});

test("FF-06-R007: a passport save whose answer is recovered from its receipt after a reload says the number wasn't sent too", async () => {
  const { toast } = require("sonner");
  const { act } = require("@testing-library/react");
  toast.success.mockClear(); toast.warning.mockClear();
  mockLoads(identity());
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await screen.findByTestId("horse-passport-edit");
  // The save's answer was lost; the receipt check completes it through the same callback as a direct answer.
  await act(async () => { await mockEditors.passport.onSuccess({ id: "p1", identity_request: { state: "not_asked", reason: "horse_changed" } }, "save"); });
  expect(toast.warning).toHaveBeenCalledWith("Passport recorded. Its microchip number wasn't sent to the owner. To ask them, enter it as the Microchip number in the form above and choose Send to the owner.");
  expect(toast.warning).toHaveBeenCalledTimes(1);
});

test("FF-06-R007: a passport saved again while its request's notice is still unconfirmed says so", async () => {
  const { toast } = require("sonner");
  toast.success.mockClear(); toast.warning.mockClear();
  mockLoads(identity());
  mockCareExecute.mockResolvedValue({ data: { id: "p1", identity_request: { state: "unconfirmed" } } });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-passport-edit"));
  await userEvent.type(screen.getByTestId("horse-passport-input-microchip_number"), "2");
  await userEvent.click(screen.getByTestId("horse-passport-save"));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith("Passport recorded. Its microchip number was sent to the owner a moment ago, and it isn't confirmed yet that they were told. In a minute, reload the page and check the request, and try again there if it says they weren't."));
  expect(toast.success).not.toHaveBeenCalledWith("Passport recorded");
});

test("FF-06-R007: a passport whose microchip number differs from the uploader's waiting request says to withdraw that one first", async () => {
  const { toast } = require("sonner");
  toast.success.mockClear(); toast.warning.mockClear();
  mockLoads(identity());
  mockCareExecute.mockResolvedValue({ data: { id: "p1", identity_request: { state: "not_asked", reason: "request_open" } } });
  render(<MemoryRouter><HorseIdentityPanel horseId="h1" /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-passport-edit"));
  await userEvent.type(screen.getByTestId("horse-passport-input-microchip_number"), "2");
  await userEvent.click(screen.getByTestId("horse-passport-save"));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith("Passport recorded. Its microchip number wasn't sent to the owner, because your earlier request to change the microchip number is still waiting for a decision. To send this one, withdraw that request, then enter the number as the Microchip number in the form above and choose Send to the owner."));
  expect(toast.success).not.toHaveBeenCalledWith("Passport recorded");
});
