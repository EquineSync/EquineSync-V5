// FF-06-R008-A: a corrected or marked vet record or injury shows its label and history, and Correct or Mark only
// where the server says this person may. "The vet's finding is wrong" never becomes a barn edit.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CorrectionActions, CorrectionHistory, CorrectionLabel, FINDING_LINE, INJURY_FIELDS, REPLACEMENT_GONE, VET_FIELDS, isRemoved } from "./ClinicalCorrection";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() }, fmtDate: (s) => s }));

const vet = { id: "v1", horse_id: "h1", title: "Lameness exam", date: "2026-11-02", vet_name: "Dr Ames",
  document_url: "https://files.example.test/exam.pdf", cost: 120, can_correct: true };

beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue({ data: {} }); });

test("each state reads in words", () => {
  const { rerender } = render(<CorrectionLabel row={{ id: "a", correction_state: "corrected" }} />);
  expect(screen.getByTestId("correction-label-a")).toHaveTextContent("Corrected");
  rerender(<CorrectionLabel row={{ id: "a", correction_state: "entered_in_error" }} />);
  expect(screen.getByTestId("correction-label-a")).toHaveTextContent("Entered in error");
  rerender(<CorrectionLabel row={{ id: "a", correction_state: "duplicate" }} />);
  expect(screen.getByTestId("correction-label-a")).toHaveTextContent("Duplicate");
  rerender(<CorrectionLabel row={{ id: "a", correction_state: "wrong_horse" }} />);
  expect(screen.getByTestId("correction-label-a")).toHaveTextContent("Recorded on the wrong horse");
  rerender(<CorrectionLabel row={{ id: "a" }} />);
  expect(screen.queryByTestId("correction-label-a")).toBeNull();
});

test("the history lists each earlier version: when, what changed, why and who", () => {
  render(<CorrectionHistory row={{ id: "v1", corrections: [
    { kind: "corrected", at: "2026-11-03", before: { title: "Lameness exam" }, after: { title: "Re-check" }, reason: "Typo", by_name: "Mia", by_role: "barn_manager" },
    { kind: "duplicate", corrected_at: "2026-11-04", reason: "Twice", corrected_by_name: "Gus", corrected_by_role: "groom" }] }} fields={VET_FIELDS} />);
  expect(screen.queryByTestId("correction-history-v1")).toBeNull();
  fireEvent.click(screen.getByTestId("correction-history-toggle-v1"));
  expect(screen.getByTestId("correction-entry-v1-0")).toHaveTextContent("2026-11-03 · Corrected · by Mia (barn manager)");
  expect(screen.getByTestId("correction-entry-v1-0")).toHaveTextContent("Title: Lameness exam → Re-check");
  expect(screen.getByTestId("correction-entry-v1-0")).toHaveTextContent("Reason: Typo");
  expect(screen.getByTestId("correction-entry-v1-1")).toHaveTextContent("2026-11-04 · Duplicate · by Gus (groom)");
});

test("a share's history has no reason or person, and says neither", () => {
  render(<CorrectionHistory row={{ id: "v1", corrections: [{ kind: "corrected", at: "2026-11-03", before: { title: "A" }, after: { title: "B" } }] }} fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("correction-history-toggle-v1"));
  const entry = screen.getByTestId("correction-entry-v1-0");
  expect(entry).toHaveTextContent("Title: A → B");
  expect(entry).not.toHaveTextContent("Reason");
  expect(entry).not.toHaveTextContent("by ");
});

test("no Correct or Mark unless the server says this person may", () => {
  render(<CorrectionActions row={{ ...vet, can_correct: false }} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.queryByTestId("correct-v1")).toBeNull();
  expect(screen.queryByTestId("mark-v1")).toBeNull();
});

test("the vet's finding is never a barn edit: it says to ask the vet, and sends nothing", () => {
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-finding"));
  expect(screen.getByTestId("correction-finding-line")).toHaveTextContent(FINDING_LINE);
  expect(screen.queryByTestId("correction-form-v1")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a typed-wrong correction sends only what changed, the reason, the version and the document it was checked against", async () => {
  const onSaved = jest.fn();
  render(<CorrectionActions row={{ ...vet, correction_version: 2 }} kind="vet-records" fields={VET_FIELDS} onSaved={onSaved} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  fireEvent.change(screen.getByTestId("correction-field-title"), { target: { value: "Lameness re-check" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typed the wrong visit" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", {
    version: 2, changes: { title: "Lameness re-check" }, reason: "Typed the wrong visit", evidence_on_file: true, evidence_url: null }));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
});

test("an injury's correction goes straight to the form and asks for no document", async () => {
  const injury = { id: "i1", horse_id: "h1", title: "Heel cut", status: "active", severity: "mild", can_correct: true };
  render(<CorrectionActions row={injury} kind="injuries" fields={INJURY_FIELDS} />);
  fireEvent.click(screen.getByTestId("correct-i1"));
  expect(screen.queryByTestId("correction-ask-i1")).toBeNull();
  expect(screen.queryByTestId("correction-evidence")).toBeNull();
  fireEvent.change(screen.getByTestId("correction-field-severity"), { target: { value: "moderate" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Wrong level" } });
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/injuries/i1/correction", {
    version: 0, changes: { severity: "moderate" }, reason: "Wrong level" }));
});

test("marking offers only replacements the server accepts and sends the one chosen", async () => {
  const replacements = [vet,
    { id: "v2", horse_id: "h1", title: "Dental float", date: "2026-11-05", can_correct: true },
    { id: "v3", horse_id: "h1", title: "Gone", correction_state: "duplicate", can_correct: false },
    { id: "v4", horse_id: "h1", title: "Someone else's", can_correct: false },
    { id: "v5", horse_id: "h2", title: "Dasher's float", can_correct: true }];
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} replacements={replacements} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  const options = () => Array.from(screen.getByTestId("marking-replacement").querySelectorAll("option")).map((o) => o.value);
  expect(options()).toEqual(["", "v2"]);   // its own horse; never itself, a marked one, or one they couldn't correct
  fireEvent.change(screen.getByTestId("marking-replacement"), { target: { value: "v2" } });
  fireEvent.change(screen.getByTestId("marking-state"), { target: { value: "wrong_horse" } });
  expect(options()).toEqual(["", "v5"]);   // on the wrong horse, the entry on another horse
  fireEvent.change(screen.getByTestId("marking-state"), { target: { value: "duplicate" } });
  expect(screen.getByTestId("marking-replacement").value).toBe("");   // a choice made for another kind doesn't carry over
  fireEvent.change(screen.getByTestId("marking-state"), { target: { value: "wrong_horse" } });
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Dasher's float" } });
  fireEvent.change(screen.getByTestId("marking-replacement"), { target: { value: "v5" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/marking", {
    version: 0, state: "wrong_horse", reason: "Dasher's float", replaced_by: "v5" }));
});

test("a replacement that leaves the list after it was chosen is never sent", async () => {
  const two = { id: "v2", horse_id: "h1", title: "Dental float", can_correct: true };
  const { rerender } = render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} replacements={[vet, two]} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.change(screen.getByTestId("marking-replacement"), { target: { value: "v2" } });
  rerender(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS}
    replacements={[vet, { ...two, correction_state: "duplicate", can_correct: false }]} />);   // marked by someone else since
  fireEvent.click(screen.getByTestId("marking-save"));
  const { toast } = require("sonner");
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(REPLACEMENT_GONE));
  expect(api.post).not.toHaveBeenCalled();
});

test("a row the server sends as removed carries nothing but its label", () => {
  expect(isRemoved({ id: "w", horse_id: "h1", correction_state: "wrong_horse" })).toBe(true);
  expect(isRemoved({ id: "w", title: "Dental float", correction_state: "wrong_horse" })).toBe(false);   // staff's whole row
  expect(isRemoved({ id: "x", title: "Exam" })).toBe(false);
});

test("each row's Correct and Mark say which entry they act on", () => {
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.getByRole("button", { name: "Correct Lameness exam" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Mark Lameness exam" })).toBeInTheDocument();
});

test("a stored date with a time still shows in the form, and isn't sent unless it changes", async () => {
  render(<CorrectionActions row={{ ...vet, date: "2026-11-02T10:00:00+00:00" }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  expect(screen.getByTestId("correction-field-date")).toHaveValue("2026-11-02T10:00:00+00:00");
  fireEvent.change(screen.getByTestId("correction-field-title"), { target: { value: "Re-check" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", expect.objectContaining({ changes: { title: "Re-check" } })));
});

test("a form compares with and sends the version of the row it opened on, even if the list refreshes meanwhile", async () => {
  const { rerender } = render(<CorrectionActions row={{ ...vet, notes: "Left fore" }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  // Someone else corrected the notes; the list refreshed while this form stayed open.
  rerender(<CorrectionActions row={{ ...vet, notes: "Right fore", correction_version: 1 }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.change(screen.getByTestId("correction-field-title"), { target: { value: "Re-check" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", expect.objectContaining({
    version: 0, changes: { title: "Re-check" } })));   // the server then refuses it as changed since it was opened
});

test("a marking sends the version of the row it opened on", async () => {
  const { rerender } = render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  rerender(<CorrectionActions row={{ ...vet, correction_version: 3 }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/marking", expect.objectContaining({ version: 0 })));
});

test("a save refused because the entry changed closes the form and reloads, so the next one opens on the new version", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This entry changed since you opened it. Reload it and try again." } } });
  const onSaved = jest.fn();
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} onSaved={onSaved} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  fireEvent.change(screen.getByTestId("correction-field-title"), { target: { value: "Re-check" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(screen.queryByTestId("correction-form-v1")).toBeNull();
  const { toast } = require("sonner");
  expect(toast.error).toHaveBeenCalledWith("This entry changed since you opened it. Reload it and try again.");
});

test("a marking refused because the entry changed closes the form and reloads too", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This entry changed since you opened it. Reload it and try again." } } });
  const onSaved = jest.fn();
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} onSaved={onSaved} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(screen.queryByTestId("marking-form-v1")).toBeNull();
});

test("a marking refused for another reason keeps the form and what was typed", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "Choose the entry that replaces this one: another entry recorded at this barn and still in use." } } });
  const onSaved = jest.fn();
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} onSaved={onSaved} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  const { toast } = require("sonner");
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(onSaved).not.toHaveBeenCalled();
  expect(screen.getByTestId("marking-reason")).toHaveValue("Twice");
});

test("a field stored blank isn't sent as a change when it wasn't edited", async () => {
  render(<CorrectionActions row={{ ...vet, notes: "", vet_name: null }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  fireEvent.change(screen.getByTestId("correction-field-title"), { target: { value: "Re-check" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", expect.objectContaining({ changes: { title: "Re-check" } })));
});

// 3b (a visit for several horses): the server says how much of a row each reader may apply, judged from the horse they
// read it under: "all", or "shared" for only what every horse's record reads alike (type, date and vet).
const SHARED = ["date", "type", "vet_name"];
const shownFields = () => VET_FIELDS.map(([k]) => k).filter((k) => screen.queryByTestId(`correction-field-${k}`));

test("3b: with 'shared', Correct offers only the type, date and vet, and there is no Mark", async () => {
  render(<CorrectionActions row={{ ...vet, can_apply: "shared" }} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.queryByTestId("mark-v1")).toBeNull();
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  expect(shownFields().sort()).toEqual(SHARED);
  fireEvent.change(screen.getByTestId("correction-field-vet_name"), { target: { value: "Dr Vail" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", expect.objectContaining({ changes: { vet_name: "Dr Vail" } })));
});

test("3b: with 'all', Correct offers every field and Mark is there", () => {
  render(<CorrectionActions row={{ ...vet, can_apply: "all" }} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.getByTestId("mark-v1")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  expect(shownFields()).toEqual(VET_FIELDS.map(([k]) => k));
});

test("3b: a row from an older server, with can_correct and no can_apply, offers everything as before", () => {
  render(<CorrectionActions row={vet} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.getByTestId("mark-v1")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  expect(shownFields()).toEqual(VET_FIELDS.map(([k]) => k));
});

test("3b: a row whose can_apply is null offers nothing, though can_correct is true for older copies", () => {
  render(<CorrectionActions row={{ ...vet, can_correct: true, can_apply: null }} kind="vet-records" fields={VET_FIELDS} />);
  expect(screen.queryByTestId("correct-v1")).toBeNull();
  expect(screen.queryByTestId("mark-v1")).toBeNull();
});

test("3b: made from a horse's page, a correction and a marking name that horse", async () => {
  const { unmount } = render(<CorrectionActions row={{ ...vet, can_apply: "all" }} kind="vet-records" fields={VET_FIELDS} horseId="h2" />);
  fireEvent.click(screen.getByTestId("correct-v1"));
  fireEvent.click(screen.getByTestId("correction-typed-wrong"));
  fireEvent.change(screen.getByTestId("correction-field-vet_name"), { target: { value: "Dr Vail" } });
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "Typo" } });
  fireEvent.click(screen.getByTestId("correction-on-file"));
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/correction", expect.objectContaining({ horse_id: "h2" })));
  unmount();
  api.post.mockClear();
  render(<CorrectionActions row={{ ...vet, can_apply: "all" }} kind="vet-records" fields={VET_FIELDS} horseId="h2" />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/vet-records/v1/marking", expect.objectContaining({ horse_id: "h2" })));
});

test("3b: with no horse named, as on the barn's Health page, no horse is sent", async () => {
  render(<CorrectionActions row={{ ...vet, can_apply: "all" }} kind="vet-records" fields={VET_FIELDS} />);
  fireEvent.click(screen.getByTestId("mark-v1"));
  fireEvent.change(screen.getByTestId("marking-reason"), { target: { value: "Twice" } });
  fireEvent.click(screen.getByTestId("marking-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
});
