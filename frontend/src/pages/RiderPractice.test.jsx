// FF-16-R002/R006: a trainer keeps a rider's practice list and replies to what the family reports.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
let mockUser = { id: "t1", barn_id: "barn-a", role: "trainer" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn() }, activeBarn: { get: () => null } }));
import { api } from "../lib/api";
import RiderPractice from "./RiderPractice";

const item = (id, text, order, extra = {}) => ({ id, text, order, version: 1, text_version: 1, status: "active", rider_id: "r1", earlier_versions: [], ...extra });
const report = { id: "rep1", item_id: "i1", practiced_on: "2026-11-01", note: "Three laps", label: "Self-reported practice. Not a lesson or an assessment.", response: null, item_changed_since: false };
const practice = { rider_id: "r1", barn_timezone: "America/Denver", self_reports: [report], observed_lessons: [{ id: "l1", start_time: "2026-10-21T00:00:00Z", trainer_name: "Dana" }], note: "There is no score here.",
  items: [item("i1", "Two-point", 1, { ai_drafted: true, ai_sources: [{ id: "lesson:l1", label: "This lesson", kind: "lesson" }, { id: "lesson_notes:l1", label: "Notes on this lesson", kind: "lesson_notes" }] }),
    item("i2", "Sitting trot", 2, { earlier_versions: [{ text_version: 1, text: "Old wording", replaced_at: "x" }] }), item("i3", "Old item", 3, { status: "archived" })] };

function serve(view = practice) {
  api.get.mockImplementation((url) => {
    if (url === "/practice/available") return Promise.resolve({ data: { available: true } });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Ada Example" }, { id: "r2", full_name: "Tia Example" }] });
    return Promise.resolve({ data: view });
  });
}
beforeEach(() => { jest.resetAllMocks(); serve(); ["post", "patch", "put"].forEach((m) => api[m].mockResolvedValue({ data: {} })); });
const open = async (rider = "r1") => {
  render(<RiderPractice />);
  fireEvent.change(await screen.findByTestId("rider-practice-rider"), { target: { value: rider } });
};
const opened = async () => { await open(); await screen.findByTestId("practice-item-i1"); };
const rereads = () => api.get.mock.calls.filter(([url]) => url === "/riders/r1/practice").length;
const first = () => within(screen.getByTestId("practice-item-i1"));

test("switched off, the page says so", async () => {
  api.get.mockImplementation((url) => (url === "/practice/available" ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: [] })));
  render(<RiderPractice />);
  expect(await screen.findByTestId("rider-practice-unavailable")).toBeInTheDocument();
});

test("a rider this person doesn't keep says so, and shows nothing", async () => {
  api.get.mockImplementation((url) => (url.endsWith("/practice") ? Promise.reject({ response: { status: 403 } }) : Promise.resolve({ data: url === "/riders" ? [{ id: "r1", full_name: "Ada" }] : { available: true } })));
  await open();
  expect(await screen.findByRole("alert")).toHaveTextContent("You do not keep this rider's practice list.");
  expect(screen.queryByText("On the list")).toBeNull();
});

test("shows items, the citations of a confirmed draft, earlier wording, reports and completed lessons", async () => {
  await opened();
  expect(screen.getByTestId("practice-ai-i1")).toHaveTextContent("From: This lesson; Notes on this lesson");
  expect(screen.queryByTestId("practice-ai-i2")).toBeNull();
  expect(screen.getByText("Old wording")).toBeInTheDocument();
  expect(screen.getByTestId("practice-report-rep1")).toHaveTextContent("Three laps");
  expect(screen.getByRole("heading", { name: "Archived" })).toBeInTheDocument();
  expect(within(screen.getByTestId("practice-item-i3")).getByRole("button", { name: "Restore" })).toBeInTheDocument();
  expect(screen.getByText(/with Dana/)).toHaveTextContent("Oct 20, 2026"); // an evening lesson, on the barn's day
});

test("adding an item clears the box and reads the list again; a failed answer keeps the request id", async () => {
  await opened();
  const box = screen.getAllByLabelText("Item")[0];
  fireEvent.change(box, { target: { value: "  Heels down  " } });
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  expect(await screen.findByText(/We couldn't confirm this was saved/)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Add to the list" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  expect(await screen.findByText("Added. The family can see it.")).toBeInTheDocument();
  const [[url, one], [, two]] = api.post.mock.calls;
  expect(url).toBe("/riders/r1/practice-items");
  expect(one.text).toBe("Heels down");
  expect(two.request_id).toBe(one.request_id);
  expect(box).toHaveValue("");
  await waitFor(() => expect(rereads()).toBe(3)); // once to open, once after the lost answer, once after the save
});

test("editing sends the version read, and a stale screen is told and shown the current list", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  fireEvent.change(first().getByLabelText("Item"), { target: { value: "Two-point, longer" } });
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "item_changed", message: "This item changed. Review it again." } } } });
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  expect(await screen.findByText("This item changed. Review it again.")).toBeInTheDocument();
  expect(api.patch).toHaveBeenCalledWith("/practice-items/i1", expect.objectContaining({ version: 1, text: "Two-point, longer" }), expect.anything());
  await waitFor(() => expect(rereads()).toBe(2));
  expect(first().getByLabelText("Item")).toHaveValue("Two-point, longer"); // the words aren't lost
});

test("an edit keeps the version it opened on: a reload under it doesn't quietly overwrite someone's wording", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  fireEvent.change(first().getByLabelText("Item"), { target: { value: "My wording" } });
  serve({ ...practice, items: [{ ...practice.items[0], version: 2, text: "A manager's wording" }, practice.items[1]] });
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "Another" } });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  const moved = await screen.findByTestId("practice-moved-i1");
  expect(moved).toHaveTextContent("A manager's wording");
  expect(first().getByRole("button", { name: "Save" })).toBeDisabled();
  fireEvent.click(first().getByRole("button", { name: "I've read it, keep my edit" }));
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/practice-items/i1", expect.objectContaining({ version: 2, text: "My wording" }), expect.anything()));
});

test("a lost answer on an edit says it can't confirm, reads the list and keeps the request id", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  fireEvent.change(first().getByLabelText("Item"), { target: { value: "New" } });
  api.patch.mockRejectedValueOnce({ message: "Network Error" });
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/We couldn't confirm this was saved/)).toBeInTheDocument();
  await waitFor(() => expect(rereads()).toBe(2));
  await waitFor(() => expect(first().getByRole("button", { name: "Save" })).toBeEnabled());
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[0][1].request_id).toBe(api.patch.mock.calls[1][1].request_id);
});

test("an item someone else archives keeps an open edit, and says what changed", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  fireEvent.change(first().getByLabelText("Item"), { target: { value: "My wording" } });
  serve({ ...practice, items: [{ ...practice.items[0], status: "archived", version: 2 }, practice.items[1]] });
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "Another" } });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  expect(await screen.findByTestId("practice-moved-i1")).toHaveTextContent("Two-point");
  expect(first().getByLabelText("Item")).toHaveValue("My wording");
});

test("an open reply survives its item being archived, and a report that leaves frees the item's actions", async () => {
  await opened();
  const row = () => within(screen.getByTestId("practice-report-rep1"));
  fireEvent.click(row().getByRole("button", { name: "Reply" }));
  fireEvent.change(row().getByLabelText("Reply"), { target: { value: "Keep me" } });
  serve({ ...practice, items: [{ ...practice.items[0], status: "archived", version: 2 }, practice.items[1]] });
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "Another" } });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  await waitFor(() => expect(rereads()).toBe(2));
  await screen.findByText("Added. The family can see it.");
  expect(row().getByLabelText("Reply")).toHaveValue("Keep me");
  serve({ ...practice, self_reports: [] });
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "Again" } });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  await waitFor(() => expect(screen.queryByTestId("practice-report-rep1")).toBeNull());
  expect(await first().findByRole("button", { name: "Archive" })).toBeInTheDocument();
});

test("the person's own save behind a lost answer isn't blamed on someone else, and saving again closes the edit", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  fireEvent.change(first().getByLabelText("Item"), { target: { value: "New" } });
  api.patch.mockRejectedValueOnce({ message: "Network Error" });
  serve({ ...practice, items: [{ ...practice.items[0], text: "New", version: 2 }, practice.items[1]] });
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  await waitFor(() => expect(rereads()).toBe(2));
  expect(screen.queryByTestId("practice-moved-i1")).toBeNull();
  await waitFor(() => expect(first().getByRole("button", { name: "Save" })).toBeEnabled());
  fireEvent.click(first().getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saved. The family sees the new wording. Their earlier reports keep the words they were made against.")).toBeInTheDocument();
  expect(api.patch.mock.calls[1][1]).toEqual(api.patch.mock.calls[0][1]); // the same request, so the server replays it
});

test("an edit says nothing about earlier reports for an item that has none", async () => {
  await opened();
  const second = within(screen.getByTestId("practice-item-i2"));
  fireEvent.click(second.getByRole("button", { name: "Edit" }));
  fireEvent.change(second.getByLabelText("Item"), { target: { value: "Rising trot" } });
  fireEvent.click(second.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saved. The family sees the new wording.")).toBeInTheDocument();
});

test("a definite refusal starts a fresh request id", async () => {
  await opened();
  const box = screen.getAllByLabelText("Item")[0];
  fireEvent.change(box, { target: { value: "Heels down" } });
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Restricted." } } });
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  await screen.findByText("Restricted.");
  await waitFor(() => expect(screen.getByRole("button", { name: "Add to the list" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Add to the list" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});

test("editing an archived item doesn't claim the family sees it", async () => {
  await opened();
  const archived = within(screen.getByTestId("practice-item-i3"));
  fireEvent.click(archived.getByRole("button", { name: "Edit" }));
  fireEvent.change(archived.getByLabelText("Item"), { target: { value: "Reworded" } });
  fireEvent.click(archived.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Saved. This item is archived, so the family's list doesn't show it.")).toBeInTheDocument();
});

test("an open edit or reply holds back the actions that could move the item away", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Edit" }));
  expect(first().queryByRole("button", { name: "Archive" })).toBeNull();
  fireEvent.click(first().getByRole("button", { name: "Cancel" }));
  expect(first().getByRole("button", { name: "Archive" })).toBeInTheDocument();
  fireEvent.click(first().getByRole("button", { name: "Reply" }));
  expect(first().queryByRole("button", { name: "Move down" })).toBeNull();
  fireEvent.click(first().getByRole("button", { name: "Cancel" }));
  expect(first().getByRole("button", { name: "Move down" })).toBeInTheDocument();
});

test("archive and restore say what the family sees", async () => {
  await opened();
  fireEvent.click(first().getByRole("button", { name: "Archive" }));
  expect(await screen.findByText("Archived. The family's list no longer shows this item.")).toBeInTheDocument();
  expect(api.patch).toHaveBeenCalledWith("/practice-items/i1", expect.objectContaining({ status: "archived" }), expect.anything());
  fireEvent.click(await screen.findByRole("button", { name: "Restore" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/practice-items/i3", expect.objectContaining({ status: "active" }), expect.anything()));
});

test("moving sends the whole list in its new order, in one request", async () => {
  serve({ ...practice, items: [...practice.items, item("i4", "Third", 4)] });
  await opened();
  expect(first().getByRole("button", { name: "Move up" })).toBeDisabled();
  expect(within(screen.getByTestId("practice-item-i4")).getByRole("button", { name: "Move down" })).toBeDisabled();
  fireEvent.click(first().getByRole("button", { name: "Move down" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put).toHaveBeenCalledWith("/riders/r1/practice-order", { item_ids: ["i2", "i1", "i4"] }, expect.anything());
  expect(api.patch).not.toHaveBeenCalled();
  await waitFor(() => expect(rereads()).toBe(2));
});

test("a list that changed under a move says so and reads it again", async () => {
  await opened();
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "item_changed", message: "This list changed. Review it again." } } } });
  fireEvent.click(first().getByRole("button", { name: "Move down" }));
  expect(await screen.findByText("This list changed. Review it again.")).toBeInTheDocument();
  await waitFor(() => expect(rereads()).toBe(2));
});

test("a reply stays private unless the box is ticked, each time", async () => {
  await opened();
  const row = () => within(screen.getByTestId("practice-report-rep1"));
  fireEvent.click(row().getByRole("button", { name: "Reply" }));
  expect(row().getByLabelText("Share this reply with the family")).not.toBeChecked();
  fireEvent.change(row().getByLabelText("Reply"), { target: { value: "Shorter reins" } });
  fireEvent.click(row().getByRole("button", { name: "Save reply" }));
  expect(await screen.findByText("Reply saved. The family can't see it.")).toBeInTheDocument();
  expect(api.put).toHaveBeenCalledWith("/practice-reports/rep1/response", expect.objectContaining({ text: "Shorter reins", shared: false }), expect.anything());
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("replaces_responded_at");
});

test("replacing a reply names the one it replaces and doesn't carry over its sharing", async () => {
  serve({ ...practice, self_reports: [{ ...report, response: { text: "Old reply", shared: true, responded_at: "2026-11-02T00:00:00+00:00" } }] });
  await opened();
  const row = () => within(screen.getByTestId("practice-report-rep1"));
  expect(row().getByText(/the family can see this/)).toBeInTheDocument();
  fireEvent.click(row().getByRole("button", { name: "Replace reply" }));
  expect(row().getByLabelText("Reply")).toHaveValue("Old reply");
  expect(row().getByLabelText("Share this reply with the family")).not.toBeChecked();
  fireEvent.click(row().getByLabelText("Share this reply with the family"));
  fireEvent.click(row().getByRole("button", { name: "Save reply" }));
  expect(await screen.findByText("Reply saved. The family can see it.")).toBeInTheDocument();
  expect(api.put).toHaveBeenCalledWith("/practice-reports/rep1/response",
    expect.objectContaining({ shared: true, replaces_responded_at: "2026-11-02T00:00:00+00:00" }), expect.anything());
});

test("a contact restriction on a shared reply shows the server's reason and keeps the words", async () => {
  await opened();
  const row = () => within(screen.getByTestId("practice-report-rep1"));
  fireEvent.click(row().getByRole("button", { name: "Reply" }));
  fireEvent.change(row().getByLabelText("Reply"), { target: { value: "Well done" } });
  fireEvent.click(row().getByLabelText("Share this reply with the family"));
  api.put.mockRejectedValueOnce({ response: { status: 403, data: { detail: "A guardian has restricted contact." } } });
  fireEvent.click(row().getByRole("button", { name: "Save reply" }));
  expect(await row().findByRole("alert")).toHaveTextContent("A guardian has restricted contact.");
  expect(row().getByLabelText("Reply")).toHaveValue("Well done");
});

test("someone else's reply under an open form keeps the words and asks before replacing it", async () => {
  await opened();
  const row = () => within(screen.getByTestId("practice-report-rep1"));
  fireEvent.click(row().getByRole("button", { name: "Reply" }));
  fireEvent.change(row().getByLabelText("Reply"), { target: { value: "My reply" } });
  serve({ ...practice, self_reports: [{ ...report, response: { text: "Their reply", shared: false, responded_at: "2026-11-03T00:00:00+00:00" } }] });
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "response_changed", message: "This report already has a response." } } } });
  fireEvent.click(row().getByRole("button", { name: "Save reply" }));
  expect(await row().findByRole("alert")).toHaveTextContent("already has a response");
  expect(await row().findByText(/Reply: Their reply/)).toBeInTheDocument();
  expect(row().getByLabelText("Reply")).toHaveValue("My reply");
  expect(row().getByRole("button", { name: "Save reply" })).toBeDisabled();
  fireEvent.click(row().getByRole("button", { name: "I've read the reply above, replace it" }));
  fireEvent.click(row().getByRole("button", { name: "Save reply" }));
  await waitFor(() => expect(api.put).toHaveBeenLastCalledWith("/practice-reports/rep1/response",
    expect.objectContaining({ replaces_responded_at: "2026-11-03T00:00:00+00:00" }), expect.anything()));
});

test("a late answer for the rider left behind isn't shown for the rider chosen now", async () => {
  let answer;
  api.get.mockImplementation((url) => {
    if (url === "/riders/r1/practice") return new Promise((resolve) => { answer = resolve; });
    if (url === "/riders/r2/practice") return Promise.resolve({ data: { ...practice, rider_id: "r2", items: [item("t1", "Tia's item", 1)], self_reports: [] } });
    return Promise.resolve({ data: url === "/riders" ? [{ id: "r1", full_name: "Ada" }, { id: "r2", full_name: "Tia" }] : { available: true } });
  });
  await open("r1");
  fireEvent.change(screen.getByTestId("rider-practice-rider"), { target: { value: "r2" } });
  expect(await screen.findByText("Tia's item")).toBeInTheDocument();
  answer({ data: practice });
  await waitFor(() => expect(screen.queryByText("Two-point")).toBeNull());
  expect(screen.getByText("Tia's item")).toBeInTheDocument();
});

test("a report shows the words it was made against where the server sends them, before its photo control", async () => {
  serve({ ...practice, private_media_enabled: true, self_reports: [
    { ...report, id: "reworded", item_id: "i2", item_changed_since: true, item_text_at_report: " Old wording. " },
    { ...report, id: "archived", item_id: "i3", item_text_at_report: "Old item" },
    { ...report, id: "no-words", item_changed_since: true },
    { ...report, id: "not-text", item_text_at_report: { text: "Two-point" } },
    report,
  ] });
  await opened();
  const note = (id) => screen.queryByTestId(`practice-report-item-note-${id}`);
  expect(note("reworded").textContent).toBe("The item has changed since this report. When this was reported, the item read: “Old wording.”");
  expect(note("archived").textContent).toBe("When this was reported, the item read: “Old item”");
  expect(note("no-words").textContent).toBe("The item has changed since this report.");
  ["not-text", "rep1"].forEach((id) => expect(note(id)).toBeNull());
  expect(note("reworded")).toHaveClass("text-equine-inkMuted");
  expect(within(screen.getByTestId("practice-item-i3")).getByTestId("practice-report-archived")).toContainElement(note("archived"));
  // The trainer is told what the family still sees of an archived item.
  expect(screen.getByText("The family's list doesn't show these items. Their earlier reports still show the words they were made against.")).toBeInTheDocument();
  // The words come before the photo control they give context to.
  const control = within(screen.getByTestId("practice-report-reworded")).getByText("Private attachment");
  expect(note("reworded").compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
