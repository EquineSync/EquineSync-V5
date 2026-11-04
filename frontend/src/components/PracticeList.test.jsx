// FF-16-R002/R005/R006: the family's practice list on My Lessons.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
let mockUser = { id: "u1", barn_id: "barn-a", role: "parent" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
import { api } from "../lib/api";
import PracticeList, { barnToday } from "./PracticeList";

const NOTE = "Drafted with AI, confirmed by your trainer.";
const report = { id: "rep1", item_id: "i1", item_version: 1, item_changed_since: true, practiced_on: "2026-11-01", note: "Three laps", kind: "self_report",
  label: "Self-reported practice. Not a lesson or an assessment.", response: { text: "Shorter reins next time", shared: true } };
const practice = { rider_id: "r1", items: [{ id: "i1", text: "Two-point", text_version: 2, ai_note: NOTE }, { id: "i2", text: "Sitting trot", text_version: 1 }],
  self_reports: [report, { ...report, id: "rep2", item_id: "gone", response: null, item_changed_since: false, note: null }],
  observed_lessons: [{ id: "l1", start_time: "2026-10-20T16:00:00+00:00", trainer_name: "Dana", kind: "lesson_completed_by_trainer" }],
  note: "Self-reports are the rider's own account." };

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
  expect(screen.getByTestId("practice-ai-note-i1")).toHaveTextContent(NOTE);
  expect(screen.queryByTestId("practice-ai-note-i2")).toBeNull();
  const first = within(screen.getByTestId("practice-item-i1"));
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("Three laps");
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("Self-reported practice. Not a lesson or an assessment.");
  expect(first.getByTestId("practice-report-rep1")).toHaveTextContent("The item has changed since this report.");
  expect(first.getByText("Trainer's reply: Shorter reins next time")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Reports on items no longer on the list" })).toBeInTheDocument();
  expect(screen.getByTestId("practice-report-rep2")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Lessons your trainer recorded as completed" })).toBeInTheDocument();
  expect(screen.getByText(/with Dana/)).toBeInTheDocument();
  expect(screen.getByText("Self-reports are the rider's own account.")).toBeInTheDocument();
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
  expect(await screen.findByRole("alert")).toHaveTextContent("it won't be counted twice");
  api.post.mockRejectedValueOnce({ message: "Network Error" });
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

test.each([["item_changed", "This item changed."], ["item_archived", "No longer on the list."]])("%s closes the form, says why and reads the list again", async (code, text) => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code, message: text } } } });
  save();
  expect(await screen.findByText(text)).toBeInTheDocument();
  expect(screen.queryByTestId("practice-form-i1")).toBeNull();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a refused date shows the server's reason and keeps the form", async () => {
  await open();
  logFirst();
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "practiced_on cannot be before this item was added." } } });
  save();
  expect(await screen.findByRole("alert")).toHaveTextContent("cannot be before this item was added");
  expect(screen.getByTestId("practice-form-i1")).toBeInTheDocument();
});

test("a minor's own login sees who keeps the list, and nothing else", async () => {
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: "A guardian keeps the practice list and reports for a rider who is a minor." } } });
  render(<PracticeList riderId="r1" zone="UTC" />);
  fireEvent.click(screen.getByRole("button", { name: "Open practice list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A guardian keeps the practice list");
  expect(screen.queryByText("Two-point")).toBeNull();
});

test("no items says so, a stale answer for another rider is not shown", async () => {
  api.get.mockResolvedValueOnce({ data: { ...practice, items: [], self_reports: [], observed_lessons: [] } });
  render(<PracticeList riderId="r1" zone="UTC" />);
  fireEvent.click(screen.getByRole("button", { name: "Open practice list" }));
  expect(await screen.findByText("Your trainer has not added practice items yet.")).toBeInTheDocument();
  api.get.mockResolvedValueOnce({ data: { ...practice, rider_id: "other" } });
  fireEvent.click(screen.getByRole("button", { name: "Refresh practice list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
});
