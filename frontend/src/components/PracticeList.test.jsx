// FF-16-R002/R005/R006: the family's practice list on My Lessons.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
let mockUser = { id: "u1", barn_id: "barn-a", role: "parent" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => null } }));
import { api } from "../lib/api";
import PracticeList, { barnToday } from "./PracticeList";

const NOTE = "AI assisted. Trainer confirmed.";
const report = { id: "rep1", item_id: "i1", item_version: 1, item_changed_since: true, practiced_on: "2026-11-01", note: "Three laps", kind: "self_report",
  label: "Self-reported practice. Not a lesson or an assessment.", response: { text: "Shorter reins next time", shared: true } };
const practice = { rider_id: "r1", items: [{ id: "i1", text: "Two-point", text_version: 2, ai_note: NOTE }, { id: "i2", text: "Sitting trot", text_version: 1 }],
  self_reports: [report, { ...report, id: "rep2", item_id: "gone", response: null, item_changed_since: false, note: null }],
  observed_lessons: [{ id: "l1", start_time: "2026-10-20T16:00:00+00:00", trainer_name: "Dana", kind: "lesson_completed_by_trainer" }],
  note: "Self-reports come from the rider or their guardian." };

beforeEach(() => { jest.resetAllMocks(); api.get.mockResolvedValue({ data: practice }); api.post.mockResolvedValue({ data: {} }); });
const open = async () => {
  render(<PracticeList riderId="r1" zone="UTC" />);
  expect(api.get).not.toHaveBeenCalled(); // nothing is read until it is opened
  fireEvent.click(screen.getByRole("button", { name: "Open practice list" }));
  await screen.findByTestId("practice-item-i1");
};
const logFirst = () => fireEvent.click(within(screen.getByTestId("practice-item-i1")).getByRole("button", { name: "Log practice" }));
const save = () => fireEvent.click(screen.getByRole("button", { name: "Save report" }));

test("items, the AI note only where the server sent one, reports, replies and completed lessons stay distinct", async () => {
  await open();
  expect(api.get).toHaveBeenCalledWith("/my-practice/r1", expect.anything());
  expect(screen.getByTestId("practice-ai-note-i1").textContent).toBe(NOTE); // word for word, founder C88
  expect(screen.queryByTestId("practice-ai-note-i2")).toBeNull();
  const first = within(screen.getByTestId("practice-item-i1"));
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("Three laps");
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("Self-reported practice. Not a lesson or an assessment.");
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("The item has changed since this report.");
  expect(first.getByText("Trainer's reply: Shorter reins next time")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Reports on items no longer on the list" })).toBeInTheDocument();
  expect(screen.getByTestId("practice-report-rep2")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Lessons the trainer recorded as completed" })).toBeInTheDocument();
  expect(screen.getByText(/with Dana/)).toBeInTheDocument();
  expect(screen.getByText("Self-reports come from the rider or their guardian.")).toBeInTheDocument();
});

test("a report names the item version and date, then the list is read again", async () => {
  await open();
  logFirst();
  const form = within(screen.getByTestId("practice-form-i1"));
  fireEvent.change(form.getByLabelText("Date practised"), { target: { value: "2026-11-02" } });
  fireEvent.change(form.getByLabelText("Note (optional)"), { target: { value: "  Felt steadier  " } });
  save();
  expect(await screen.findByText("Practice logged.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/practice-items/i1/reports",
    expect.objectContaining({ item_version: 2, practiced_on: "2026-11-02", note: "Felt steadier" }), expect.anything());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("practice-form-i1")).toBeNull();
});

test("the date can't be after the barn's today and defaults to it", async () => {
  expect(barnToday("America/Denver", new Date("2026-11-03T02:00:00Z"))).toBe("2026-11-02");
  await open();
  logFirst();
  const input = within(screen.getByTestId("practice-form-i1")).getByLabelText("Date practised");
  expect(input).toHaveValue(barnToday("UTC"));
  expect(input).toHaveAttribute("max", barnToday("UTC"));
});

test("a lost answer keeps the request id on retry, and a changed report gets a new one", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't confirm this was saved");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2)); // a saved report would now show on the list
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  // Cancelling and reopening the form doesn't lose the attempt.
  fireEvent.click(within(screen.getByTestId("practice-item-i1")).getByRole("button", { name: "Cancel" }));
  logFirst();
  save();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save report" })).toBeEnabled());
  fireEvent.change(screen.getByLabelText("Note (optional)"), { target: { value: "Changed" } });
  save();
  await screen.findByText("Practice logged.");
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[0]);
});

test("a changed item keeps the typed note, and the next save names the new version", async () => {
  await open();
  logFirst();
  fireEvent.change(screen.getByLabelText("Note (optional)"), { target: { value: "Keep me" } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "item_changed", message: "This item changed." } } } });
  api.get.mockResolvedValueOnce({ data: { ...practice, items: [{ ...practice.items[0], text: "Two-point, longer", text_version: 3 }, practice.items[1]] } });
  save();
  expect(await screen.findByText("This item changed.")).toBeInTheDocument();
  expect(await screen.findByText("Two-point, longer")).toBeInTheDocument();
  expect(screen.getByLabelText("Note (optional)")).toHaveValue("Keep me");
  save();
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/practice-items/i1/reports", expect.objectContaining({ item_version: 3, note: "Keep me" }), expect.anything()));
});

test("an archived item leaves the list, with the reason", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "item_archived", message: "No longer on the list." } } } });
  api.get.mockResolvedValueOnce({ data: { ...practice, items: [practice.items[1]] } });
  save();
  expect(await screen.findByText("No longer on the list.")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByTestId("practice-item-i1")).toBeNull());
  expect(screen.queryByTestId("practice-form-i1")).toBeNull();
});

test("a save refused with 403 replaces the list with the server's sentence", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Refused." } } });
  api.get.mockRejectedValueOnce({ response: { status: 403, data: { detail: "A guardian keeps the practice list." } } });
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("A guardian keeps the practice list");
  expect(screen.queryByText("Two-point")).toBeNull();
  expect(screen.queryByTestId("practice-form-i1")).toBeNull();
});

test("a save refused with 404 locks the list away", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Rider not found" } } });
  save();
  expect(await screen.findByText(/The practice list is unavailable/)).toBeInTheDocument();
  expect(screen.queryByText("Two-point")).toBeNull();
});

test("the list holds still while a save is out, so its answer always has somewhere to land", async () => {
  await open();
  logFirst();
  let answer;
  api.post.mockReturnValueOnce(new Promise((_, reject) => { answer = reject; }));
  save();
  const stuck = () => [screen.getByRole("button", { name: "Refresh practice list" }), screen.getByRole("button", { name: "Close practice list" }),
    within(screen.getByTestId("practice-item-i1")).getByRole("button", { name: "Cancel" }),
    within(screen.getByTestId("practice-item-i2")).getByRole("button", { name: "Log practice" })];
  expect(await screen.findByRole("button", { name: "Saving…" })).toBeDisabled();
  stuck().forEach((button) => expect(button).toBeDisabled());
  await act(async () => { answer({ response: { status: 422, data: { detail: "Refused." } } }); });
  expect(await screen.findByRole("alert")).toHaveTextContent("Refused.");
  stuck().forEach((button) => expect(button).toBeEnabled());
});

test("a report saved, then the same words again, are two reports", async () => {
  await open();
  logFirst();
  save();
  await screen.findByText("Practice logged.");
  logFirst();
  save();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(first).not.toBe(second);
});

test("after a lost answer an unchanged report goes again as first sent, even if the item changed meanwhile", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  api.get.mockResolvedValueOnce({ data: { ...practice, items: [{ ...practice.items[0], text_version: 3 }, practice.items[1]] } });
  save();
  await screen.findByRole("alert");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save report" })).toBeEnabled());
  save();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second.request_id).toBe(first.request_id);
  expect(second.item_version).toBe(2);
});

test("a 403 the read doesn't share, like a read-only barn, still shows the server's sentence and keeps the note", async () => {
  await open();
  logFirst();
  fireEvent.change(screen.getByLabelText("Note (optional)"), { target: { value: "Keep me" } });
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "This barn is read-only." } } });
  save();
  expect(await screen.findByText("This barn is read-only.")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Note (optional)")).toHaveValue("Keep me");
  expect(screen.getByText("This barn is read-only.")).toBeInTheDocument();
});

test("no earlier message stays beside the sentence that replaces the list", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "item_changed", message: "This item changed." } } } });
  api.get.mockRejectedValueOnce({ response: { status: 403, data: { detail: "A guardian keeps the practice list." } } });
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("A guardian keeps the practice list");
  expect(screen.queryByText("This item changed.")).toBeNull();
});

test("a failed refresh keeps the list and the form on screen", async () => {
  await open();
  logFirst();
  fireEvent.change(screen.getByLabelText("Note (optional)"), { target: { value: "Keep me" } });
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  fireEvent.click(screen.getByRole("button", { name: "Refresh practice list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.getByLabelText("Note (optional)")).toHaveValue("Keep me");
});

test("a zone the browser doesn't know falls back to its own clock", () => {
  expect(barnToday("Not/AZone", new Date("2026-11-03T12:00:00Z"))).toMatch(/^2026-11-0\d$/);
});

test("a refused date shows the server's reason and keeps the form", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "The date you practised can't be before this item was added." } } });
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("can't be before this item was added");
  expect(screen.getByTestId("practice-form-i1")).toBeInTheDocument();
});

test("a minor's own login sees who keeps the list, and nothing else", async () => {
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: "A guardian keeps the practice list and reports for a rider who is a minor." } } });
  render(<PracticeList riderId="r1" zone="UTC" />);
  fireEvent.click(screen.getByRole("button", { name: "Open practice list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A guardian keeps the practice list");
  expect(screen.queryByText("Two-point")).toBeNull();
});

test("an empty list says so without claiming nothing was ever added, and a stale answer for another rider is not shown", async () => {
  api.get.mockResolvedValueOnce({ data: { ...practice, items: [], self_reports: [], observed_lessons: [] } });
  render(<PracticeList riderId="r1" zone="UTC" />);
  fireEvent.click(screen.getByRole("button", { name: "Open practice list" }));
  expect(await screen.findByText("No practice items are on the list right now.")).toBeInTheDocument();
  api.get.mockResolvedValueOnce({ data: { ...practice, rider_id: "other" } });
  fireEvent.click(screen.getByRole("button", { name: "Refresh practice list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
});


test("the guardian must confirm the named private reviewer before a file or report is submitted", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path.endsWith("/media-reviewer")
    ? { reviewer_id: "trainer-1", reviewer_name: "Dana", policy_version: "practice-media-v1", purpose: "private_practice_review" }
    : { ...practice, private_media_enabled: true } }));
  await open();
  logFirst();
  const file = new File(["synthetic"], "practice.png", { type: "image/png" });
  fireEvent.change(await screen.findByLabelText("Choose a PNG up to 1 MiB"), { target: { files: [file] } });
  expect(screen.getByRole("checkbox", { name: /share this photo with Dana/ })).not.toBeChecked();
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("confirm who may review it");
  expect(api.post).not.toHaveBeenCalled();
});

test("lost photo report acknowledgment retries the original binding without uploading or withdrawing again", async () => {
  // Jest 27's jsdom has no crypto global, so stub the whole object PrivatePracticeFile digests with.
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { configurable: true,
    value: { subtle: { digest: async () => new Uint8Array(32).buffer } } });
  try {
    const consent = "b".repeat(64);
    const withMedia = { ...practice, private_media_enabled: true,
      items: practice.items.map(item => ({ ...item, version: item.text_version })) };
    api.get.mockImplementation(async path => ({ data: path.endsWith("/media-reviewer") ?
      { reviewer_id: "trainer-1", reviewer_name: "Dana", policy_version: "practice-media-v1", purpose: "private_practice_review" } :
      withMedia }));
    api.put.mockResolvedValue({ status: 204 });
    const reports = [];
    api.post.mockImplementation(async (path, body) => {
      if (path.endsWith("/media-consents")) return { data: { consent_id: consent } };
      reports.push(body);
      if (reports.length === 1) throw Error("reply lost after commit");
      return { data: { id: "original-report" } };
    });
    await open(); logFirst();
    const file = new File(["synthetic"], "practice.png", { type: "image/png" });
    file.arrayBuffer = async () => new Uint8Array(file.size).buffer;
    fireEvent.change(await screen.findByLabelText("Choose a PNG up to 1 MiB"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("checkbox", { name: /share this photo with Dana/ }));
    save();
    await screen.findByText(/couldn't confirm this was saved/i);
    save();
    await screen.findByText("Practice logged.");
    expect(reports).toHaveLength(2);
    expect(reports[1]).toEqual(reports[0]);
    expect(reports[1].evidence).toEqual({ consent_id: consent });
    expect(api.put).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls.filter(([url]) => url.endsWith("/media-consents"))).toHaveLength(1);
    expect(api.delete).not.toHaveBeenCalled();
  } finally {
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else delete globalThis.crypto;
  }
});

test("a photo report refused with 404 says where an outstanding photo consent can be withdrawn", async () => {
  // Jest 27's jsdom has no crypto global, so stub the whole object PrivatePracticeFile digests with.
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { configurable: true,
    value: { subtle: { digest: async () => new Uint8Array(32).buffer } } });
  try {
    const withMedia = { ...practice, private_media_enabled: true,
      items: practice.items.map(item => ({ ...item, version: item.text_version })) };
    api.get.mockImplementation(async path => ({ data: path.endsWith("/media-reviewer") ?
      { reviewer_id: "trainer-1", reviewer_name: "Dana", policy_version: "practice-media-v1", purpose: "private_practice_review" } :
      withMedia }));
    api.put.mockResolvedValue({ status: 204 });
    api.post.mockImplementation(path => (path.endsWith("/media-consents")
      ? Promise.resolve({ data: { consent_id: "c".repeat(64) } })
      : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } })));
    await open(); logFirst();
    const file = new File(["synthetic"], "practice.png", { type: "image/png" });
    file.arrayBuffer = async () => new Uint8Array(file.size).buffer;
    fireEvent.change(await screen.findByLabelText("Choose a PNG up to 1 MiB"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("checkbox", { name: /share this photo with Dana/ }));
    save();
    expect(await screen.findByText(/Private review is unavailable/))
      .toHaveTextContent("reopen My lessons or Settings → Your data");
    expect(api.delete).not.toHaveBeenCalled();
  } finally {
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else delete globalThis.crypto;
  }
});

test("a report shows the words it was made against where the server sends them, before its photo control", async () => {
  const row = (extra) => ({ ...report, response: null, ...extra });
  api.get.mockResolvedValue({ data: { ...practice, private_media_enabled: true, self_reports: [
    row({ id: "reworded", item_text_at_report: " Two-point, 3 x 1 minute. " }),
    row({ id: "archived", item_id: "gone", item_changed_since: false, item_text_at_report: "Walk on a long rein" }),
    row({ id: "no-words" }),
    row({ id: "same", item_changed_since: false }),
    row({ id: "not-text", item_changed_since: false, item_text_at_report: { text: "Walk" } }),
    row({ id: "blank", item_changed_since: false, item_text_at_report: "   " }),
  ] } });
  await open();
  const note = (id) => screen.queryByTestId(`practice-report-item-note-${id}`);
  expect(note("reworded").textContent).toBe("The item has changed since this report. When this was reported, the item read: “Two-point, 3 x 1 minute.”");
  expect(note("archived").textContent).toBe("When this was reported, the item read: “Walk on a long rein”");
  expect(note("no-words").textContent).toBe("The item has changed since this report.");
  ["same", "not-text", "blank"].forEach((id) => expect(note(id)).toBeNull());
  expect(note("reworded")).toHaveClass("text-equine-inkMuted");
  // An archived item's report sits under the earlier heading, where no item text is shown at all.
  expect(screen.getByText("Reports on items no longer on the list").nextElementSibling).toContainElement(note("archived"));
  // The words come before the photo control they give context to.
  const control = within(screen.getByTestId("practice-report-reworded")).getByText("Private attachment");
  expect(note("reworded").compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
